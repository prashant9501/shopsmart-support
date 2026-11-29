#!/usr/bin/env bash
# =====================================================================
# ShopSmart Support - one-shot EC2 setup script
# ---------------------------------------------------------------------
# Target : AWS EC2, Ubuntu Server 24.04 LTS (x86_64), user "ubuntu"
# Project: must live in /opt/shopsmart-support (the systemd units use
#          that path). Full walkthrough: EC2_DEPLOYMENT.md
#
# Usage (from the project root, after copying the project to the server):
#     sudo bash deploy/setup.sh              # first install AND every update
#     sudo bash deploy/setup.sh --reindex    # also rebuild the policy index
#     sudo bash deploy/setup.sh --help
#
# Run it with "bash ..." so it works even when the executable bit was
# lost (for example after unzipping a file made on Windows).
#
# The script is idempotent: it is safe to run again and again. A re-run
# re-installs packages, re-copies the systemd and nginx files and
# restarts the services, so it is also the "deploy new code" command.
#
# What it does, in order (each step is printed as it runs):
#    1. Pre-flight checks     root, Ubuntu 24.04, python3.12, project path, user
#    2. System packages       apt update/upgrade + python3.12-venv, nginx, ufw, sqlite3 ...
#    3. Line endings          strip Windows CRLF from the config/deploy files
#    4. File ownership        the whole project belongs to "ubuntu"
#    5. Python environment    .venv + pip install -r requirements.txt
#    6. Secrets (.env)        create from .env.example, auto-generate the two
#                             random secrets, STOP if you still must fill the rest
#    7. Manager secret        .env.manager with a separate CHAINLIT_AUTH_SECRET
#    8. Tests                 pytest (fake models: free, no API key used)
#    9. Policy index          python -m scripts.ingest_policies (first run / --reindex)
#   10. systemd services      install, enable and (re)start backend, customer, manager
#   11. Backend health        wait for GET /api/v1/health
#   12. nginx                 install the site, test the config, reload
#   13. Firewall (UFW)        allow SSH, 80, 8080 - nothing else
#   14. Final check           every service active, both web ports answering
#
# Exit codes: 0 = deployed, 2 = stopped on purpose (fill in .env and
# re-run), anything else = a step failed (the failing line is printed).
# =====================================================================

set -Eeuo pipefail   # stop on any error, unset variable, or failed pipe

# ---------------------------------------------------------------------
# Settings - change these only if you also change the systemd units
# ---------------------------------------------------------------------
readonly PROJECT_DIR="/opt/shopsmart-support"
readonly SERVICE_USER="ubuntu"
readonly PYTHON_BINARY="python3.12"
readonly VIRTUAL_ENV_DIR="${PROJECT_DIR}/.venv"
readonly SECRETS_FILE="${PROJECT_DIR}/.env"
readonly SECRETS_TEMPLATE="${PROJECT_DIR}/.env.example"
readonly MANAGER_SECRETS_FILE="${PROJECT_DIR}/.env.manager"
readonly POLICY_INDEX_DIR="${PROJECT_DIR}/data/chroma"
readonly SERVICE_NAMES=(shopsmart-backend shopsmart-customer shopsmart-manager)
readonly NGINX_SITE_NAME="shopsmart-support.conf"
readonly BACKEND_HEALTH_URL="http://127.0.0.1:8001/api/v1/health"
readonly HEALTH_WAIT_SECONDS=120

# Secrets the person deploying must type in; the script cannot invent them.
readonly MANUAL_SECRET_NAMES=(OPENAI_API_KEY MANAGER_PASSWORD CUSTOMER_DEMO_PASSWORD)
# Secrets that are just long random strings; the script generates them if empty.
readonly GENERATED_SECRET_NAMES=(MANAGER_TOKEN CHAINLIT_AUTH_SECRET)

# Never stop at an interactive apt / needrestart dialog.
export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a

# ---------------------------------------------------------------------
# Command-line options
# ---------------------------------------------------------------------
REBUILD_POLICY_INDEX="no"
for argument in "$@"; do
    case "${argument}" in
        --reindex) REBUILD_POLICY_INDEX="yes" ;;
        -h|--help)
            sed -n '2,45p' "$0"   # print the header comment above
            exit 0 ;;
        *)
            echo "Unknown option: ${argument} (try --help)" >&2
            exit 1 ;;
    esac
done

# ---------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------
readonly COLOR_RED='\033[0;31m'
readonly COLOR_GREEN='\033[0;32m'
readonly COLOR_YELLOW='\033[1;33m'
readonly COLOR_BLUE='\033[1;34m'
readonly COLOR_RESET='\033[0m'
STEP_NUMBER=0

# Print a numbered step heading.
print_step() {
    STEP_NUMBER=$((STEP_NUMBER + 1))
    echo -e "\n${COLOR_BLUE}==> Step ${STEP_NUMBER}: $1${COLOR_RESET}"
}

# Print a success line.
print_success() { echo -e "${COLOR_GREEN}  [ok] $1${COLOR_RESET}"; }

# Print an informational / warning line.
print_note() { echo -e "${COLOR_YELLOW}  [..] $1${COLOR_RESET}"; }

# Print an error line to stderr.
print_failure() { echo -e "${COLOR_RED}  [error] $1${COLOR_RESET}" >&2; }

# On any unexpected failure, say which line broke before exiting.
report_unexpected_failure() {
    print_failure "Step ${STEP_NUMBER} failed at line $1 of deploy/setup.sh (command: $2)."
    print_failure "Fix the problem above and re-run: sudo bash deploy/setup.sh"
}
trap 'report_unexpected_failure "${LINENO}" "${BASH_COMMAND}"' ERR

# Run a command as the service user (so new files are never owned by root).
run_as_service_user() {
    sudo -u "${SERVICE_USER}" -H "$@"
}

# Return success if KEY has a non-empty value in the given env file.
secret_has_value() {
    local secret_name="$1" env_file_path="$2"
    grep -Eq "^${secret_name}=.+" "${env_file_path}"
}

# Print a URL-safe random string (fine for tokens and JWT signing secrets).
generate_random_secret() {
    "${PYTHON_BINARY}" -c "import secrets; print(secrets.token_urlsafe(48))"
}

# Fill KEY in the env file with a value: replace an empty "KEY=" line,
# or append the line when the key is not there at all. Never touches a
# key that already has a value.
fill_empty_secret() {
    local secret_name="$1" secret_value="$2" env_file_path="$3"
    if grep -Eq "^${secret_name}=$" "${env_file_path}"; then
        # The generated value is URL-safe (A-Z a-z 0-9 - _), so "|" is a safe sed delimiter.
        sed -i "s|^${secret_name}=$|${secret_name}=${secret_value}|" "${env_file_path}"
    elif ! grep -Eq "^${secret_name}=" "${env_file_path}"; then
        echo "${secret_name}=${secret_value}" >> "${env_file_path}"
    fi
}

# Ask the EC2 instance metadata service (IMDSv2, token first) for the public IP.
lookup_public_ip() {
    local metadata_token
    metadata_token=$(curl -s --max-time 2 -X PUT "http://169.254.169.254/latest/api/token" \
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60" || true)
    if [[ -n "${metadata_token}" ]]; then
        curl -s --max-time 2 -H "X-aws-ec2-metadata-token: ${metadata_token}" \
            "http://169.254.169.254/latest/meta-data/public-ipv4" || true
    fi
}

# =====================================================================
# 1. Pre-flight checks
# =====================================================================
print_step "Pre-flight checks"

if [[ "${EUID}" -ne 0 ]]; then
    print_failure "Run this script with sudo:  sudo bash deploy/setup.sh"
    exit 1
fi

# The systemd units hard-code /opt/shopsmart-support, so the project must be there.
SCRIPT_PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${SCRIPT_PROJECT_DIR}" != "${PROJECT_DIR}" ]]; then
    print_failure "The project is in ${SCRIPT_PROJECT_DIR}, but it must be in ${PROJECT_DIR}."
    print_failure "Move it there (see EC2_DEPLOYMENT.md, Step 4) and run the script again."
    exit 1
fi
for required_file in config.yaml requirements.txt .env.example backend/main.py \
                     frontend/customer_app.py frontend/manager_app.py \
                     "deploy/nginx/${NGINX_SITE_NAME}"; do
    if [[ ! -f "${PROJECT_DIR}/${required_file}" ]]; then
        print_failure "Missing ${PROJECT_DIR}/${required_file} - is the whole project copied?"
        exit 1
    fi
done
print_success "Project found in ${PROJECT_DIR}"

if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
    print_failure "User '${SERVICE_USER}' does not exist (use the Ubuntu AMI, whose default user is 'ubuntu')."
    exit 1
fi
print_success "Service user '${SERVICE_USER}' exists"

# Chainlit 2.x needs Python < 3.14. Ubuntu 24.04's default is 3.12; Ubuntu
# 26.04's is 3.14, which is why this project targets 24.04.
source /etc/os-release
if [[ "${ID:-}" != "ubuntu" || "${VERSION_ID:-}" != "24.04" ]]; then
    print_note "This script is written for Ubuntu 24.04 LTS; this server is ${PRETTY_NAME:-unknown}."
    if ! apt-cache show python3.12-venv >/dev/null 2>&1; then
        print_failure "python3.12 is not available from apt here. Launch an Ubuntu 24.04 LTS instance instead."
        exit 1
    fi
fi
print_success "Operating system: ${PRETTY_NAME}"

# =====================================================================
# 2. System packages
# =====================================================================
print_step "System packages (this takes a few minutes the first time)"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q \
    python3.12 python3.12-venv \
    nginx \
    git curl unzip \
    sqlite3 \
    ufw
print_success "Installed: python3.12, python3.12-venv, nginx, git, curl, unzip, sqlite3, ufw"
# (certbot is only needed for the optional HTTPS step; see EC2_DEPLOYMENT.md.)

# =====================================================================
# 3. Line endings
# =====================================================================
# Files saved on Windows end lines with CRLF. systemd, nginx and bash all
# misread the extra "\r", so strip it from every file this script installs or reads.
print_step "Normalising line endings (CRLF -> LF)"
for text_file in "${PROJECT_DIR}"/deploy/systemd/*.service \
                 "${PROJECT_DIR}/deploy/nginx/${NGINX_SITE_NAME}" \
                 "${PROJECT_DIR}/.env.example" \
                 "${PROJECT_DIR}/config.yaml" \
                 "${PROJECT_DIR}/requirements.txt"; do
    sed -i 's/\r$//' "${text_file}"
done
if [[ -f "${SECRETS_FILE}" ]]; then
    sed -i 's/\r$//' "${SECRETS_FILE}"
fi
print_success "Line endings are Unix style"

# =====================================================================
# 4. File ownership
# =====================================================================
# The services run as "ubuntu" and write to data/ (SQLite + ChromaDB) and to
# Chainlit's .chainlit/ and .files/ folders, so the whole tree must be theirs.
print_step "File ownership"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${PROJECT_DIR}"
print_success "${PROJECT_DIR} is owned by ${SERVICE_USER}"

# =====================================================================
# 5. Python environment
# =====================================================================
print_step "Python virtual environment and packages"
if [[ ! -x "${VIRTUAL_ENV_DIR}/bin/python" ]]; then
    run_as_service_user "${PYTHON_BINARY}" -m venv "${VIRTUAL_ENV_DIR}"
    print_success "Created ${VIRTUAL_ENV_DIR}"
else
    print_success "Reusing ${VIRTUAL_ENV_DIR}"
fi
run_as_service_user "${VIRTUAL_ENV_DIR}/bin/python" -m pip install --quiet --upgrade pip
run_as_service_user "${VIRTUAL_ENV_DIR}/bin/python" -m pip install --quiet -r "${PROJECT_DIR}/requirements.txt"
print_success "Installed requirements.txt ($("${VIRTUAL_ENV_DIR}/bin/python" --version))"

# =====================================================================
# 6. Secrets (.env)
# =====================================================================
print_step "Secrets file (.env)"
if [[ ! -f "${SECRETS_FILE}" ]]; then
    cp "${SECRETS_TEMPLATE}" "${SECRETS_FILE}"
    print_note "Created .env from .env.example"
fi

for secret_name in "${GENERATED_SECRET_NAMES[@]}"; do
    if ! secret_has_value "${secret_name}" "${SECRETS_FILE}"; then
        fill_empty_secret "${secret_name}" "$(generate_random_secret)" "${SECRETS_FILE}"
        print_success "Generated a random ${secret_name}"
    fi
done

# Only the service user may read the secrets.
chown "${SERVICE_USER}:${SERVICE_USER}" "${SECRETS_FILE}"
chmod 600 "${SECRETS_FILE}"

missing_secret_names=()
for secret_name in "${MANUAL_SECRET_NAMES[@]}"; do
    if ! secret_has_value "${secret_name}" "${SECRETS_FILE}"; then
        missing_secret_names+=("${secret_name}")
    fi
done
if [[ ${#missing_secret_names[@]} -gt 0 ]]; then
    trap - ERR
    echo
    print_note "Stopping here on purpose: .env still needs these values:"
    for secret_name in "${missing_secret_names[@]}"; do
        print_note "    ${secret_name}"
    done
    echo
    echo "  1. Edit the file:   sudo -u ${SERVICE_USER} nano ${SECRETS_FILE}"
    echo "  2. Fill in the values (OPENAI_API_KEY=sk-..., any passwords you like)."
    echo "  3. Run this script again:   sudo bash deploy/setup.sh"
    echo
    exit 2
fi
print_success ".env has all five secrets (permissions 600, owner ${SERVICE_USER})"

# =====================================================================
# 7. Manager console signing secret (.env.manager)
# =====================================================================
# The manager console must not accept a customer's login token, so it
# signs its tokens with a different CHAINLIT_AUTH_SECRET.
# shopsmart-manager.service loads this file with EnvironmentFile=.
print_step "Manager console signing secret (.env.manager)"
if [[ ! -f "${MANAGER_SECRETS_FILE}" ]] || ! secret_has_value CHAINLIT_AUTH_SECRET "${MANAGER_SECRETS_FILE}"; then
    {
        echo "# Read by shopsmart-manager.service (EnvironmentFile=). Created by deploy/setup.sh."
        echo "# A signing secret used ONLY by the manager console, different from the one in .env."
        echo "CHAINLIT_AUTH_SECRET=$(generate_random_secret)"
    } > "${MANAGER_SECRETS_FILE}"
    print_success "Generated ${MANAGER_SECRETS_FILE}"
else
    print_success "Reusing ${MANAGER_SECRETS_FILE}"
fi
chown "${SERVICE_USER}:${SERVICE_USER}" "${MANAGER_SECRETS_FILE}"
chmod 600 "${MANAGER_SECRETS_FILE}"

# =====================================================================
# 8. Tests
# =====================================================================
# The tests use fake models: they are free and do not call OpenAI.
# A failure here stops the deploy before anything is (re)started.
print_step "Running the test suite (fake models, no API cost)"
(cd "${PROJECT_DIR}" && run_as_service_user "${VIRTUAL_ENV_DIR}/bin/python" -m pytest -q -p no:cacheprovider)
print_success "All tests passed"

# =====================================================================
# 9. Policy index (ChromaDB)
# =====================================================================
# Embeds data/policies.md with OpenAI (a few cents at most) and saves the
# vectors to data/chroma/. Only needed once, or after policies.md or the
# chunking settings in config.yaml change (then use --reindex).
print_step "Policy index (data/chroma)"
if [[ "${REBUILD_POLICY_INDEX}" == "yes" || ! -d "${POLICY_INDEX_DIR}" ]]; then
    (cd "${PROJECT_DIR}" && run_as_service_user "${VIRTUAL_ENV_DIR}/bin/python" -m scripts.ingest_policies)
    print_success "Policy index built"
else
    print_success "Policy index already exists (use --reindex to rebuild it)"
fi

# =====================================================================
# 10. systemd services
# =====================================================================
print_step "systemd services: ${SERVICE_NAMES[*]}"
for service_name in "${SERVICE_NAMES[@]}"; do
    install -m 644 "${PROJECT_DIR}/deploy/systemd/${service_name}.service" "/etc/systemd/system/${service_name}.service"
done
systemctl daemon-reload
# reset-failed clears an earlier "start limit hit" so a re-run always starts cleanly.
systemctl reset-failed "${SERVICE_NAMES[@]}" 2>/dev/null || true
systemctl enable "${SERVICE_NAMES[@]}" --quiet
# restart (not start) so a re-run after a code update loads the new code.
systemctl restart "${SERVICE_NAMES[@]}"
print_success "Installed, enabled at boot, and (re)started"

# =====================================================================
# 11. Backend health
# =====================================================================
# At start-up the backend opens the databases and, by default, makes one
# tiny test call per model, so it needs a few seconds before it answers.
print_step "Waiting for the backend health check (up to ${HEALTH_WAIT_SECONDS} s)"
health_response=""
for (( waited_seconds = 0; waited_seconds < HEALTH_WAIT_SECONDS; waited_seconds += 3 )); do
    if health_response=$(curl -s --max-time 5 "${BACKEND_HEALTH_URL}"); then
        break
    fi
    sleep 3
done
if [[ -z "${health_response}" ]]; then
    print_failure "The backend did not answer ${BACKEND_HEALTH_URL}. Its last log lines:"
    journalctl -u shopsmart-backend -n 30 --no-pager >&2 || true
    exit 1
fi
echo "  ${health_response}"
if [[ "${health_response}" == *'"status":"ok"'* ]]; then
    print_success "Backend is healthy"
else
    print_note "Backend is up but DEGRADED - read the JSON above:"
    print_note "  policy_chunks 0  -> run: sudo bash deploy/setup.sh --reindex"
    print_note "  a model 'error'  -> check OPENAI_API_KEY and the model names in config.yaml"
fi

# =====================================================================
# 12. nginx
# =====================================================================
print_step "nginx reverse proxy"
install -m 644 "${PROJECT_DIR}/deploy/nginx/${NGINX_SITE_NAME}" "/etc/nginx/sites-available/${NGINX_SITE_NAME}"
ln -sf "/etc/nginx/sites-available/${NGINX_SITE_NAME}" "/etc/nginx/sites-enabled/${NGINX_SITE_NAME}"
# The default "Welcome to nginx" site also listens on port 80; remove it.
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable nginx --quiet
systemctl reload-or-restart nginx
print_success "nginx: port 80 -> customer chat, port 8080 -> manager console"

# =====================================================================
# 13. Firewall (UFW)
# =====================================================================
# Second line of defence behind the EC2 security group. SSH is allowed
# BEFORE enabling, so the current session is never locked out.
print_step "Firewall (UFW)"
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 8080/tcp >/dev/null
ufw --force enable >/dev/null
print_success "UFW active: 22 (SSH), 80 (customer), 8080 (manager) allowed; 8000-8002 stay closed"

# =====================================================================
# 14. Final check
# =====================================================================
print_step "Final check"
all_checks_passed="yes"
for service_name in "${SERVICE_NAMES[@]}" nginx; do
    if systemctl is-active --quiet "${service_name}"; then
        print_success "${service_name} is active"
    else
        print_failure "${service_name} is NOT active - see: journalctl -u ${service_name} -n 50"
        all_checks_passed="no"
    fi
done
# Chainlit can take a few seconds to bind its port after a restart.
for public_port in 80 8080; do
    status_code="000"
    for attempt_number in {1..20}; do
        status_code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "http://127.0.0.1:${public_port}/" || true)
        [[ "${status_code}" == "200" ]] && break
        sleep 3
    done
    if [[ "${status_code}" == "200" ]]; then
        print_success "http://127.0.0.1:${public_port}/ answers 200 through nginx"
    else
        print_failure "http://127.0.0.1:${public_port}/ answered ${status_code} (502 = the Chainlit app behind it is not up yet)"
        all_checks_passed="no"
    fi
done

public_ip_address="$(lookup_public_ip)"
public_ip_address="${public_ip_address:-<EC2 public IP>}"

echo
if [[ "${all_checks_passed}" == "yes" ]]; then
    echo -e "${COLOR_GREEN}=====================================================${COLOR_RESET}"
    echo -e "${COLOR_GREEN} ShopSmart Support is deployed${COLOR_RESET}"
    echo -e "${COLOR_GREEN}=====================================================${COLOR_RESET}"
else
    echo -e "${COLOR_YELLOW}Deployed with problems - see the [error] lines above.${COLOR_RESET}"
fi
cat <<SUMMARY

  Customer chat    : http://${public_ip_address}/       (user CUST-0001 ... CUST-0010, password CUSTOMER_DEMO_PASSWORD)
  Manager console  : http://${public_ip_address}:8080/  (user manager, password MANAGER_PASSWORD)
  Backend health   : curl ${BACKEND_HEALTH_URL}   (on the server only)

  Logs             : journalctl -u shopsmart-backend -f   (also shopsmart-customer, shopsmart-manager)
  Restart all      : sudo systemctl restart ${SERVICE_NAMES[*]}
  Deploy new code  : copy it in, then run  sudo bash deploy/setup.sh  again

  The browser can only reach these URLs if the EC2 security group allows
  ports 80 and 8080 from your IP (EC2_DEPLOYMENT.md, Step 1).
SUMMARY

# apt upgrade may have installed a new kernel; the services come back by
# themselves after a reboot because they are enabled.
if [[ -f /var/run/reboot-required ]]; then
    echo
    print_note "Ubuntu asks for a reboot to finish installing updates: sudo reboot"
fi

trap - ERR
if [[ "${all_checks_passed}" != "yes" ]]; then
    exit 1
fi
