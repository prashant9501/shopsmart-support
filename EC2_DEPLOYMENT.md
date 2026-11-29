# Deploying ShopSmart Support on AWS EC2

This guide deploys the ShopSmart customer-support system (FastAPI backend + two Chainlit apps) to a single AWS EC2 server, running behind nginx and managed by systemd.

Most of the work is done by one script, [`deploy/setup.sh`](deploy/setup.sh). This guide explains each step it takes, and also gives the matching manual commands, so you know what is on the server and how to fix it.

> **Scope:** a single-server, plain-HTTP practice deployment, reachable only from your own IP address. An optional HTTPS section is at the end. Docker and Lambda are not covered.

---

## Contents

1. [What you are deploying](#1-what-you-are-deploying)
2. [Prerequisites](#2-prerequisites)
3. [Step 1 - Launch the EC2 instance](#step-1---launch-the-ec2-instance)
4. [Step 2 - Connect over SSH](#step-2---connect-over-ssh)
5. [Step 3 - Copy the project to /opt/shopsmart-support](#step-3---copy-the-project-to-optshopsmart-support)
6. [Step 4 - First run of the setup script](#step-4---first-run-of-the-setup-script)
7. [Step 5 - Fill in the secrets](#step-5---fill-in-the-secrets)
8. [Step 6 - Second run: the full deployment](#step-6---second-run-the-full-deployment)
9. [Step 7 - Verify the deployment](#step-7---verify-the-deployment)
10. [Step 8 - Try the application](#step-8---try-the-application)
11. [What setup.sh does, step by step (and the manual equivalent)](#what-setupsh-does-step-by-step-and-the-manual-equivalent)
12. [The deployment files explained](#the-deployment-files-explained)
13. [Configuration reference](#configuration-reference)
14. [Managing the services](#managing-the-services)
15. [Updating the application](#updating-the-application)
16. [Backups](#backups)
17. [Troubleshooting](#troubleshooting)
18. [Optional: HTTPS with a domain name](#optional-https-with-a-domain-name)
19. [Removing the deployment](#removing-the-deployment)
20. [Security checklist](#security-checklist)
21. [Cost notes](#cost-notes)

---

## 1. What you are deploying

```
                          EC2 instance (Ubuntu 24.04 LTS)
                  ┌────────────────────────────────────────────────────────────┐
 Customer browser │  nginx :80   ──►  shopsmart-customer  (Chainlit 127.0.0.1:8000) ──┐
 ───────────────► │                                                                   ├─► shopsmart-backend ──► OpenAI API
 Manager browser  │  nginx :8080 ──►  shopsmart-manager   (Chainlit 127.0.0.1:8002) ──┘   (FastAPI 127.0.0.1:8001)
 ───────────────► │                                                                        │
                  │                                     /opt/shopsmart-support/data/  ◄────┘
                  │                                       chroma/               policy vectors (ChromaDB)
                  │                                       checkpoints.db        LangGraph memory + paused tickets
                  │                                       support.db            sessions, turns, escalation queue
                  │                                       chainlit_customer.db  customer chat history
                  └────────────────────────────────────────────────────────────┘
```

**Four processes, all started by systemd:**

| systemd unit | What it runs | Listens on | Reachable from the internet? |
|---|---|---|---|
| `shopsmart-backend` | `python -m backend.main` (FastAPI + LangGraph, 1 uvicorn worker) | `127.0.0.1:8001` | **No.** Only the two apps call it |
| `shopsmart-customer` | `chainlit run frontend/customer_app.py` | `127.0.0.1:8000` | Through nginx on port **80** |
| `shopsmart-manager` | `chainlit run frontend/manager_app.py` | `127.0.0.1:8002` | Through nginx on port **8080** |
| `nginx` (Ubuntu's own unit) | Reverse proxy with WebSocket support | `0.0.0.0:80`, `0.0.0.0:8080` | Yes, limited to your IP by the security group |

**Fixed locations on the server:**

| Path | Contents |
|---|---|
| `/opt/shopsmart-support/` | The project (owned by user `ubuntu`) |
| `/opt/shopsmart-support/.venv/` | Python 3.12 virtual environment |
| `/opt/shopsmart-support/.env` | The five secrets (mode `600`) |
| `/opt/shopsmart-support/.env.manager` | The manager console's own signing secret (mode `600`) |
| `/opt/shopsmart-support/data/` | JSON data files, plus generated `chroma/` and `*.db` |
| `/etc/systemd/system/shopsmart-*.service` | Copies of `deploy/systemd/*.service` |
| `/etc/nginx/sites-available/shopsmart-support.conf` | Copy of `deploy/nginx/shopsmart-support.conf` (symlinked into `sites-enabled/`) |
| `/var/log/nginx/shopsmart-*.log` | nginx access and error logs, one pair per app |

The systemd units hard-code `/opt/shopsmart-support` and the `ubuntu` user. Install the project at exactly that path. The setup script refuses to run anywhere else.

---

## 2. Prerequisites

| You need | Notes |
|---|---|
| An AWS account | Permission to launch EC2 instances and edit security groups |
| An OpenAI API key | It must have access to the models in `config.yaml` (`models.primary`, `models.secondary`, `models.embedding`) and some credit |
| An SSH client | Built into macOS, Linux and Windows 10/11 (PowerShell `ssh`) |
| The project files | `https://github.com/prashant9501/shopsmart-support` (or the folder on your laptop) |
| *(Optional)* a domain name | Only needed for the HTTPS section |

---

## Step 1 - Launch the EC2 instance

In the AWS Console, go to **EC2 → Instances → Launch instances**:

| Setting | Value | Why |
|---|---|---|
| Name | `shopsmart-support` | Any name |
| AMI | **Ubuntu Server 24.04 LTS**, 64-bit **(x86)** | See the warning below |
| Instance type | **t3.medium** (2 vCPU, 4 GiB RAM) | Three Python processes plus ChromaDB, with headroom for `pip install`. Smaller sizes are untested |
| Key pair | Create one (`.pem`) or pick an existing one | Needed for SSH |
| Storage | **20 GiB gp3** | The OS, the virtual environment (ChromaDB and its dependencies are large) and the data |
| Metadata version (Advanced details) | **V2 only (token required)** | AWS's recommended setting. The setup script uses IMDSv2 to look up the public IP |

> ⚠️ **Use Ubuntu 24.04, not 26.04.** Ubuntu 26.04 LTS ships Python 3.14 as its only Python. Chainlit 2.12 (pinned in `requirements.txt`) supports only Python 3.10–3.13, so `pip install` fails there. Ubuntu 24.04 ships Python 3.12, the version this project is tested with, and is supported until 2029. The setup script stops with a clear message if `python3.12` cannot be installed.

### Security group (inbound rules)

| Type | Port | Source | Used for |
|---|---|---|---|
| SSH | 22 | **My IP** | Your terminal |
| Custom TCP | 80 | **My IP** | Customer chat |
| Custom TCP | 8080 | **My IP** | Manager console |

- Do **not** open 8000, 8001 or 8002. Those ports listen only on `127.0.0.1`, and nginx is the only way in.
- This is plain HTTP, so passwords cross the network unencrypted. Keep every rule limited to **My IP**.
- If your home IP changes, update the rules (**EC2 → Security Groups → Edit inbound rules**).

### Recommended: an Elastic IP

A normal public IP changes every time the instance is stopped and started. To keep the same address, go to **EC2 → Elastic IPs → Allocate**, then **Associate** it with the instance. An Elastic IP has an hourly charge; release it when you tear down.

---

## Step 2 - Connect over SSH

Find the **Public IPv4 address** on the instance's details page.

**macOS / Linux:**

```bash
chmod 400 ~/Downloads/shopsmart-key.pem          # ssh refuses keys others can read
ssh -i ~/Downloads/shopsmart-key.pem ubuntu@<EC2-PUBLIC-IP>
```

**Windows (PowerShell):**

```powershell
# Make the key readable only by you (the Windows equivalent of chmod 400)
icacls .\shopsmart-key.pem /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i .\shopsmart-key.pem ubuntu@<EC2-PUBLIC-IP>
```

Type `yes` the first time, when ssh asks to trust the host. The prompt changes to `ubuntu@ip-...:~$`.

---

## Step 3 - Copy the project to /opt/shopsmart-support

First create the folder and give it to the `ubuntu` user (on the server):

```bash
sudo mkdir -p /opt/shopsmart-support
sudo chown ubuntu:ubuntu /opt/shopsmart-support
```

Then use **one** of the two options below.

### Option A - `git clone` (recommended)

```bash
git clone https://github.com/prashant9501/shopsmart-support.git /opt/shopsmart-support
```

The folder must be empty for `git clone` to work; the `mkdir` above leaves it empty. If you work from your own fork, use its URL instead. If the repository is private, clone with a GitHub personal access token or a deploy key.

### Option B - copy it from your laptop with `scp`

On **your laptop**, from the folder that **contains** `shopsmart-support/`, make an archive without your local virtual environment, secrets or generated data. `tar` is built into Windows 10/11, macOS and Linux:

```bash
tar --exclude=.venv --exclude=.env --exclude=__pycache__ --exclude=.pytest_cache \
    --exclude=data/chroma --exclude="data/*.db*" --exclude=.chainlit --exclude=.files \
    -czf shopsmart-support.tar.gz shopsmart-support
scp -i <your-key.pem> shopsmart-support.tar.gz ubuntu@<EC2-PUBLIC-IP>:/tmp/
```

(In PowerShell, write the command on one line, without the `\` continuations.)

Then on **the server**:

```bash
tar -xzf /tmp/shopsmart-support.tar.gz -C /opt/        # unpacks into /opt/shopsmart-support/
ls /opt/shopsmart-support                              # you should see config.yaml, backend/, deploy/ ...
```

> Do **not** copy your laptop's `.venv`. A Windows virtual environment cannot run on Linux; the setup script builds a fresh one.
> If you have a `.zip` instead, run `sudo apt-get install -y unzip`, then `unzip` it so that `config.yaml` ends up directly inside `/opt/shopsmart-support/`.

---

## Step 4 - First run of the setup script

```bash
cd /opt/shopsmart-support
sudo bash deploy/setup.sh
```

Use `sudo bash deploy/setup.sh` rather than `./deploy/setup.sh`. It works even when the file lost its executable bit, which happens with archives made on Windows. `sudo bash deploy/setup.sh --help` prints the list of steps.

On a fresh server, the first run installs the system packages and the Python environment, which takes a few minutes. It then **stops on purpose** at the secrets step, with **exit code 2**:

```
==> Step 6: Secrets file (.env)
  [..] Created .env from .env.example
  [ok] Generated a random MANAGER_TOKEN
  [ok] Generated a random CHAINLIT_AUTH_SECRET

  [..] Stopping here on purpose: .env still needs these values:
  [..]     OPENAI_API_KEY
  [..]     MANAGER_PASSWORD
  [..]     CUSTOMER_DEMO_PASSWORD
```

The script generated the two values that are just long random strings. The other three need a real API key and passwords that you choose, so the script leaves them to you.

---

## Step 5 - Fill in the secrets

```bash
sudo -u ubuntu nano /opt/shopsmart-support/.env
```

| Key | What to put | Filled by |
|---|---|---|
| `OPENAI_API_KEY` | Your OpenAI key, `sk-...` | **You** |
| `MANAGER_PASSWORD` | Password for the manager console (username `manager`) | **You** |
| `CUSTOMER_DEMO_PASSWORD` | One shared password for all demo customers (username = customer ID) | **You** |
| `MANAGER_TOKEN` | Shared secret the manager console sends to the backend | Script (random) |
| `CHAINLIT_AUTH_SECRET` | Signs the customer app's login tokens | Script (random) |

Save with **Ctrl+O, Enter**, and exit with **Ctrl+X**. Write values without quotes or spaces around `=`, for example `MANAGER_PASSWORD=Blue-Harbour-42`.

> Only secrets go in `.env`. Every other setting (models, chunking, ports, escalation rules) is in `config.yaml`, which is committed to git, so never put a secret there.

---

## Step 6 - Second run: the full deployment

```bash
sudo bash deploy/setup.sh
```

This time the script runs all 14 steps: tests, the policy index, the systemd services, the health check, nginx and the firewall. It ends with a summary like this:

```
=====================================================
 ShopSmart Support is deployed
=====================================================

  Customer chat    : http://203.0.113.10/       (user CUST-0001 ... CUST-0010, password CUSTOMER_DEMO_PASSWORD)
  Manager console  : http://203.0.113.10:8080/  (user manager, password MANAGER_PASSWORD)
  Backend health   : curl http://127.0.0.1:8001/api/v1/health   (on the server only)
  ...
```

If any line shows `[error]`, see [Troubleshooting](#troubleshooting). The script can be re-run safely at any time.

---

## Step 7 - Verify the deployment

Run these on the server:

```bash
# 1. All three app services and nginx should be "active (running)"
systemctl status shopsmart-backend shopsmart-customer shopsmart-manager nginx --no-pager

# 2. Backend health: everything "ok"
curl -s http://127.0.0.1:8001/api/v1/health; echo
```

A healthy backend answers:

```json
{"status":"ok","policy_chunks":<number above 0>,"support_db_ok":true,
 "model_health":{"<primary model>":"ok","<secondary model>":"ok"}}
```

| Health field | Meaning if it is wrong |
|---|---|
| `"status":"degraded"` | One of the fields below is not right |
| `"policy_chunks":0` | The policy index is missing. Run `sudo bash deploy/setup.sh --reindex` |
| `"support_db_ok":false` | `data/support.db` cannot be opened. Check ownership (`ls -l data/`) |
| a model shows `"error: ..."` | Bad `OPENAI_API_KEY`, no credit, or a wrong model name in `config.yaml` |

```bash
# 3. Both public ports answer through nginx (expect 200)
curl -s -o /dev/null -w "customer %{http_code}\n" http://127.0.0.1/
curl -s -o /dev/null -w "manager  %{http_code}\n" http://127.0.0.1:8080/

# 4. Only nginx (and SSH) listen on public addresses; 8000-8002 are 127.0.0.1 only
sudo ss -tlnp | grep -E ':(22|80|8080|8000|8001|8002)\b'
```

Then, from **your laptop's browser**:

- Customer chat: `http://<EC2-PUBLIC-IP>/`
- Manager console: `http://<EC2-PUBLIC-IP>:8080/`

---

## Step 8 - Try the application

1. Open `http://<EC2-PUBLIC-IP>/` and log in as **`CUST-0001`** (John Smith, bronze tier) with your `CUSTOMER_DEMO_PASSWORD`.
   - Ask: `Hi, I ordered a Bluetooth Speaker last week. Order ORD-00002. Has it been delivered?` → answered on the quick-answer path.
   - Then: `Thanks for checking. Actually, I want to return it. The speaker has a buzzing sound.` → the returns specialist still knows the order number.
2. Log out and log in as **`CUST-0010`** (Mary Thomas, platinum). Ask: `Where is my order ORD-00073?` → the chat says a manager is reviewing it.
3. Open `http://<EC2-PUBLIC-IP>:8080/` and log in as **`manager`** with your `MANAGER_PASSWORD`. Click **Review WEB-…**, read the ticket and type your notes, for example `Offer a 10% discount on the next order and share the tracking details`.
4. Within about 10 seconds (`frontend.poll_interval_seconds`), Mary's chat shows the reply written from your notes.
5. Close Mary's tab, reopen `http://<EC2-PUBLIC-IP>/` and pick the chat from the history sidebar. It reopens with its messages and its agent memory.

You can keep both tabs open in the same browser. Each app has its own login cookie, so logging into one does not log you out of the other (see [the deployment files explained](#the-deployment-files-explained)).

---

## What setup.sh does, step by step (and the manual equivalent)

The script prints `==> Step N:` for each of these. If you prefer to deploy by hand, or need to redo one piece, run the commands in the right-hand column from `/opt/shopsmart-support`.

| # | Step | What happens and why | Manual equivalent |
|---|---|---|---|
| 1 | **Pre-flight checks** | Must be root; project must be at `/opt/shopsmart-support` (the units hard-code it) with all key files present; user `ubuntu` must exist; Python 3.12 must be installable | `pwd; id ubuntu; cat /etc/os-release` |
| 2 | **System packages** | `apt-get update` + `upgrade`, then installs `python3.12`, `python3.12-venv`, `nginx`, `git`, `curl`, `unzip`, `sqlite3`, `ufw`. Runs non-interactively, so no restart dialogs appear | `sudo apt-get update && sudo apt-get upgrade -y && sudo apt-get install -y python3.12 python3.12-venv nginx git curl unzip sqlite3 ufw` |
| 3 | **Line endings** | Strips Windows CRLF from the units, the nginx file, `.env.example`, `.env`, `config.yaml` and `requirements.txt`. systemd and nginx misread a stray `\r` | `sed -i 's/\r$//' deploy/systemd/*.service deploy/nginx/*.conf .env* config.yaml requirements.txt` |
| 4 | **File ownership** | `chown -R ubuntu:ubuntu` on the project. The services run as `ubuntu` and must write `data/`, `.chainlit/` and `.files/` | `sudo chown -R ubuntu:ubuntu /opt/shopsmart-support` |
| 5 | **Python environment** | Creates `.venv` with Python 3.12 **as user ubuntu** (no root-owned files), upgrades pip and installs `requirements.txt` | `python3.12 -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -r requirements.txt` |
| 6 | **Secrets (`.env`)** | Copies `.env.example` if there is no `.env`; fills empty `MANAGER_TOKEN` and `CHAINLIT_AUTH_SECRET` with random values; sets mode `600`; **stops with exit 2** if any of the three manual secrets is empty | `cp .env.example .env && nano .env && chmod 600 .env` (generate values with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| 7 | **Manager secret (`.env.manager`)** | Creates `.env.manager` with a **separate** `CHAINLIT_AUTH_SECRET`, mode `600`. `shopsmart-manager.service` loads it, so the manager console never accepts a customer's login token. An existing file is reused, so logins survive re-runs | `printf 'CHAINLIT_AUTH_SECRET=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" > .env.manager && chmod 600 .env.manager` |
| 8 | **Tests** | `pytest` with fake models: free, and no OpenAI calls. A failure stops the deployment **before** any running service is touched | `.venv/bin/python -m pytest -q` |
| 9 | **Policy index** | Runs `python -m scripts.ingest_policies` when `data/chroma/` does not exist yet, or when you pass `--reindex`. Embeds `data/policies.md` (well under one cent) | `.venv/bin/python -m scripts.ingest_policies` |
| 10 | **systemd services** | Installs the three unit files, runs `daemon-reload`, clears any earlier "start limit hit", **enables** them at boot and **restarts** them, so a re-run loads new code | `sudo cp deploy/systemd/*.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable shopsmart-backend shopsmart-customer shopsmart-manager && sudo systemctl restart shopsmart-backend shopsmart-customer shopsmart-manager` |
| 11 | **Backend health** | Polls `GET /api/v1/health` for up to 120 s (start-up makes one tiny test call per model) and prints the JSON. On no answer, prints the last 30 backend log lines | `curl -s http://127.0.0.1:8001/api/v1/health` |
| 12 | **nginx** | Installs the site into `sites-available/`, symlinks it into `sites-enabled/`, removes the default site, **tests** the config (`nginx -t`), then reloads | `sudo cp deploy/nginx/shopsmart-support.conf /etc/nginx/sites-available/ && sudo ln -sf /etc/nginx/sites-available/shopsmart-support.conf /etc/nginx/sites-enabled/ && sudo rm -f /etc/nginx/sites-enabled/default && sudo nginx -t && sudo systemctl reload nginx` |
| 13 | **Firewall (UFW)** | Allows SSH **first** (so you are never locked out), then 80 and 8080, and enables UFW. Ports 8000–8002 stay closed | `sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 8080/tcp && sudo ufw --force enable` |
| 14 | **Final check** | Each service must be `active`, and ports 80 and 8080 must answer `200`. Prints the URLs, using the public IP from IMDSv2. Says so if Ubuntu wants a reboot after updates | `systemctl is-active shopsmart-backend shopsmart-customer shopsmart-manager nginx` |

**Exit codes:** `0` means deployed, `2` means stopped on purpose (fill in `.env`, then re-run), and any other code means a step failed. The failing step, line and command are printed in red.

**Options:**

| Command | Use it when |
|---|---|
| `sudo bash deploy/setup.sh` | First install, and every later code update |
| `sudo bash deploy/setup.sh --reindex` | `data/policies.md` or `config.yaml → chunking.*` / `retrieval.*` changed |
| `sudo bash deploy/setup.sh --help` | Print the step list |

---

## The deployment files explained

```
deploy/
├── setup.sh                           # the 14-step installer described above
├── nginx/
│   └── shopsmart-support.conf         # port 80 -> :8000, port 8080 -> :8002, WebSocket-aware
└── systemd/
    ├── shopsmart-backend.service      # FastAPI backend   127.0.0.1:8001
    ├── shopsmart-customer.service     # customer chat     127.0.0.1:8000
    └── shopsmart-manager.service      # manager console   127.0.0.1:8002
```

Each file is commented line by line. The important choices are:

### systemd units

| Setting | Value | Why |
|---|---|---|
| `User=` / `Group=` | `ubuntu` | Never run the app as root. `ubuntu` owns `/opt/shopsmart-support` |
| `WorkingDirectory=` | `/opt/shopsmart-support` | `settings.py` and `frontend_config.py` read `config.yaml` and `.env` from the project root, and every relative path in `config.yaml` (`data/...`) starts there. Chainlit also loads `.env` from its working directory |
| `ExecStart=` (backend) | `.venv/bin/python -m backend.main` | Uses the host and port from `config.yaml` and **exactly one uvicorn worker**. SQLite and the in-process LangGraph graph cannot be shared across processes, so never add `--workers` |
| `ExecStart=` (apps) | `.venv/bin/chainlit run frontend/<app>.py --host 127.0.0.1 --port <port> --headless` | `--headless` stops Chainlit trying to open a browser. **The port is set here**: `frontend.customer_port` / `manager_port` in `config.yaml` are not used at start-up, so change all three places together (unit, `config.yaml`, nginx upstream) |
| `Wants=` / `After=` | `network-online.target` (+ `shopsmart-backend.service` for the apps) | The backend calls OpenAI as it starts. The apps start after the backend, but are not stopped when it restarts |
| `Restart=on-failure`, `RestartSec=5` | | A crash restarts the process after 5 s |
| `StartLimitIntervalSec=300`, `StartLimitBurst=5` | in `[Unit]` | After 5 failed starts in 5 minutes (for example a missing secret), systemd gives up instead of looping. Clear it with `sudo systemctl reset-failed <unit>` |
| `Environment=PYTHONUNBUFFERED=1` | | Log lines reach `journalctl` immediately |
| `Environment=CHAINLIT_AUTH_COOKIE_NAME=...` | `shopsmart_customer_session` / `shopsmart_manager_session` | Browsers share cookies between **ports** of the same host. With Chainlit's default name (`access_token`) for both apps, logging in on :8080 would log the customer out on :80, and the reverse |
| `EnvironmentFile=` (manager only) | `/opt/shopsmart-support/.env.manager` | Gives the manager console its own `CHAINLIT_AUTH_SECRET`. Chainlit only checks a login token's **signature**, so with one shared secret, a logged-in customer could open the manager console without its password. Variables set by systemd take priority over `.env` (python-dotenv never overrides them) |
| `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full` | | Light hardening: no privilege escalation, a private `/tmp`, and a read-only `/usr`, `/boot` and `/etc` |
| `SyslogIdentifier=` | the unit name | Clean log tags in `journalctl` |

### nginx site

| Setting | Why |
|---|---|
| Two `server` blocks, `listen 80` and `listen 8080` | One public port per app |
| `upstream shopsmart_customer_app` / `shopsmart_manager_app` | Named back-ends, `127.0.0.1:8000` and `:8002` |
| `map $http_upgrade $connection_upgrade` + `proxy_set_header Upgrade/Connection` + `proxy_http_version 1.1` | Chainlit runs over a **WebSocket**. Without these headers, the page loads but never connects |
| `proxy_read_timeout 600s` (customer) / `1800s` (manager) | A specialist ticket can take a while, and the manager has up to 30 minutes to type notes (`NOTES_TIMEOUT_SECONDS`) |
| `proxy_buffering off` | Replies stream straight through |
| `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Real-IP` | Chainlit sees the real client and scheme |
| `client_max_body_size 20m` | Bounds the size of chat uploads |
| Per-app `access_log` / `error_log` | `/var/log/nginx/shopsmart-customer-*.log`, `shopsmart-manager-*.log` |

nginx itself is managed by Ubuntu's standard `nginx.service` unit. This project only adds a site file and needs no unit of its own.

---

## Configuration reference

### Secrets: `/opt/shopsmart-support/.env` (git-ignored, mode 600)

| Key | Used by |
|---|---|
| `OPENAI_API_KEY` | Backend, `scripts/ingest_policies.py` |
| `MANAGER_TOKEN` | Backend (checks the `X-Manager-Token` header) and manager console (sends it) |
| `MANAGER_PASSWORD` | Manager console login |
| `CUSTOMER_DEMO_PASSWORD` | Customer chat login |
| `CHAINLIT_AUTH_SECRET` | Customer chat (the manager console's comes from `.env.manager`) |

### Secrets: `/opt/shopsmart-support/.env.manager` (git-ignored, mode 600)

| Key | Used by |
|---|---|
| `CHAINLIT_AUTH_SECRET` | Manager console only, loaded by `shopsmart-manager.service` |

### Settings: `config.yaml` (committed)

The values that matter for a deployment:

| Key | Default | Notes |
|---|---|---|
| `models.primary` / `secondary` / `embedding` | see file | Your key must have access to all three |
| `models.check_models_on_start` | `true` | One tiny call per model at backend start-up, which shows up in `/health`. Set `false` to skip it |
| `backend.host` / `backend.port` | `127.0.0.1` / `8001` | Keep the host as `127.0.0.1`. If you change the port, also change `frontend.backend_url` |
| `frontend.backend_url` | `http://127.0.0.1:8001/api/v1` | Where both apps call the backend |
| `frontend.customer_port` / `manager_port` | `8000` / `8002` | **Informational only.** The real ports are the `--port` flags in the systemd units |
| `frontend.request_timeout_seconds` | `180` | App → backend timeout. Keep it below nginx's `proxy_read_timeout` |
| `paths.*`, `retrieval.chroma_path` | `data/...` | Relative to `/opt/shopsmart-support` |

After changing `config.yaml`, restart the services: `sudo systemctl restart shopsmart-backend shopsmart-customer shopsmart-manager`. After changing `chunking.*` or `retrieval.*`, also rebuild the index with `--reindex`.

---

## Managing the services

```bash
# Status of everything
systemctl status shopsmart-backend shopsmart-customer shopsmart-manager nginx --no-pager

# Restart / stop / start all three app services
sudo systemctl restart shopsmart-backend shopsmart-customer shopsmart-manager
sudo systemctl stop    shopsmart-backend shopsmart-customer shopsmart-manager
sudo systemctl start   shopsmart-backend shopsmart-customer shopsmart-manager

# Start at boot (setup.sh already did this) / stop starting at boot
sudo systemctl enable  shopsmart-backend shopsmart-customer shopsmart-manager
sudo systemctl disable shopsmart-backend shopsmart-customer shopsmart-manager

# After editing a unit file in /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart shopsmart-backend

# A unit hit its start limit ("start request repeated too quickly")
sudo systemctl reset-failed shopsmart-backend && sudo systemctl start shopsmart-backend
```

### Logs

```bash
journalctl -u shopsmart-backend -f                      # follow live (Ctrl+C to stop)
journalctl -u shopsmart-customer -n 100 --no-pager      # last 100 lines
journalctl -u shopsmart-manager --since "15 min ago"
journalctl -u shopsmart-backend -u shopsmart-customer -u shopsmart-manager -f   # all three together
journalctl -u shopsmart-backend -b                      # since the last boot
```

### nginx

```bash
sudo nginx -t                                           # test the configuration (always before a reload)
sudo systemctl reload nginx                             # apply config changes without dropping connections
sudo tail -f /var/log/nginx/shopsmart-customer-access.log
sudo tail -f /var/log/nginx/shopsmart-customer-error.log
sudo tail -f /var/log/nginx/shopsmart-manager-error.log
```

### Firewall

```bash
sudo ufw status verbose
```

---

## Updating the application

1. Get the new code into `/opt/shopsmart-support`:
   - **git:** `cd /opt/shopsmart-support && git pull`
   - **archive:** repeat [Step 3, Option B](#option-b---copy-it-from-your-laptop-with-scp). Extracting over the folder keeps `.env`, `.env.manager`, `.venv` and `data/*.db`, because the archive excludes them.
2. Re-run the script:

   ```bash
   sudo bash deploy/setup.sh               # add --reindex if policies.md or chunking changed
   ```

The script installs any new requirements, runs the tests **before** touching the running services, re-installs the unit and nginx files, and restarts everything. If the tests fail, the old version keeps running.

Paused tickets and chat histories survive restarts. They live in `data/checkpoints.db`, `data/support.db` and `data/chainlit_customer.db`.

---

## Backups

The files that matter are in `data/`:

| File | Contents | If lost |
|---|---|---|
| `data/checkpoints.db` | LangGraph memory + paused (escalated) tickets | Open conversations and pending reviews are gone |
| `data/support.db` | Sessions, turns, escalation queue | History and queue are gone |
| `data/chainlit_customer.db` | Customer chat history sidebar | Sidebar history is gone |
| `data/chroma/` | Policy vectors | Rebuild with `--reindex` |
| `.env`, `.env.manager` | Secrets | Re-create them (users must log in again) |

**Consistent copy while the services run** (`sqlite3 .backup` is safe on a live database; `cp` is not):

```bash
backup_dir=~/shopsmart-backup-$(date +%Y%m%d-%H%M)
mkdir -p "$backup_dir"
for database_file in checkpoints support chainlit_customer; do
    sqlite3 /opt/shopsmart-support/data/${database_file}.db ".backup '$backup_dir/${database_file}.db'"
done
sudo cp /opt/shopsmart-support/.env /opt/shopsmart-support/.env.manager "$backup_dir/"
sudo chown ubuntu:ubuntu "$backup_dir"/.env*
```

**Whole-disk backup:** go to **EC2 → Volumes → select the root volume → Actions → Create snapshot**. You can also automate snapshots with **Amazon Data Lifecycle Manager**.

---

## Troubleshooting

Start with these two commands. They answer most questions:

```bash
systemctl status shopsmart-backend shopsmart-customer shopsmart-manager nginx --no-pager
journalctl -u shopsmart-backend -n 50 --no-pager
```

| Symptom | Likely cause | Fix |
|---|---|---|
| `/usr/bin/env: 'bash\r': No such file or directory` | `setup.sh` has Windows line endings | `sed -i 's/\r$//' deploy/setup.sh` and run it again (`.gitattributes` prevents this for git checkouts) |
| Script: `The project is in ..., but it must be in /opt/shopsmart-support` | Copied to another folder | Move it: `sudo mv <folder> /opt/shopsmart-support` |
| Script: `python3.12 is not available from apt here` | Not Ubuntu 24.04 (for example 26.04) | Launch an Ubuntu **24.04** LTS instance |
| `pip install` fails on `chainlit` | Python 3.14 in the venv | Same as above: use Ubuntu 24.04 / Python 3.12 |
| Script exits with code 2 | Empty secrets in `.env` | [Step 5](#step-5---fill-in-the-secrets), then re-run |
| Script stops at "Running the test suite" | Code or package problem | Read the pytest output. Running services were not touched |
| Log: `Missing secrets in .env: ...` | `.env` incomplete or unreadable | Fill it in; check `ls -l .env` shows owner `ubuntu`, mode `-rw-------` |
| Manager: `Failed to load environment files` | `.env.manager` missing | `sudo bash deploy/setup.sh` re-creates it |
| `start request repeated too quickly` | 5 failed starts in 5 min | Fix the cause from the journal, then `sudo systemctl reset-failed <unit>` |
| Health: `"policy_chunks":0` | No policy index | `sudo bash deploy/setup.sh --reindex` |
| Health: a model shows `error: AuthenticationError` | Wrong `OPENAI_API_KEY` | Fix `.env`, then restart the backend |
| Health: a model shows `error: NotFoundError` | Model name not available to your key | Fix `models.*` in `config.yaml`, then restart |
| Browser: page times out | Security group does not allow your **current** IP on 80/8080 | Update the inbound rules |
| Browser: `502 Bad Gateway` | The Chainlit app behind nginx is down or still starting | `journalctl -u shopsmart-customer -n 50` (or `-manager`) |
| Page loads but never connects (keeps reconnecting) | WebSocket not passed through | Check the `Upgrade`/`Connection` lines are in the installed site, run `sudo nginx -t`, then reload |
| Customer login rejected | Unknown ID, wrong password, or backend down | Use `CUST-0001` … `CUST-0010`; check `CUSTOMER_DEMO_PASSWORD`; `curl` the health URL |
| Manager queue: `Could not load the queue (...)` | Backend down, or `MANAGER_TOKEN` mismatch | Both apps read the same `.env`; restart both after changing it |
| Logged out of one app after logging into the other | Old unit files without `CHAINLIT_AUTH_COOKIE_NAME` | Re-run `sudo bash deploy/setup.sh` to install the current units |
| `database is locked` | More than one backend process | Run only `shopsmart-backend`, with one worker. Stop any manual `python -m backend.main` |
| `Address already in use` on 8000/8001/8002 | A manually started copy is still running | `sudo ss -tlnp \| grep -E ':800[0-2]'`, then stop that process |
| `nginx: [emerg] ...` from `nginx -t` | Syntax error, or another site on 80/8080 | Read the line number it reports; `ls /etc/nginx/sites-enabled/` should list only `shopsmart-support.conf` |
| Locked out of SSH after enabling UFW | SSH was not allowed first | Use **EC2 Instance Connect** or the **Serial Console**, then `sudo ufw allow OpenSSH` (setup.sh always allows SSH first) |
| Out of memory, processes killed (`dmesg` shows `oom-kill`) | Instance too small | Resize to t3.medium (**Instance state → Stop → Actions → Instance settings → Change instance type**) |

**Run the backend by hand** to watch it start (stop the service first, so the port is free):

```bash
sudo systemctl stop shopsmart-backend
cd /opt/shopsmart-support
sudo -u ubuntu .venv/bin/python -m backend.main       # Ctrl+C to stop
sudo systemctl start shopsmart-backend
```

---

## Optional: HTTPS with a domain name

Plain HTTP is fine for a practice project restricted to your IP. For anything shared, use HTTPS. Let's Encrypt certificates are free and need a domain name.

**1. DNS.** Create two `A` records pointing to the instance's Elastic IP, for example `shop.example.com` (customers) and `manager.example.com` (manager). Two host names on port 443 replace the `:8080` port.

**2. Security group.** Open **80 and 443 to `0.0.0.0/0`**. Let's Encrypt must reach port 80 from the internet to verify the domain, and certbot renews the certificates automatically before they expire, so port 80 must stay reachable. Protect the apps with their passwords. You can then remove the 8080 rule.

**3. Point each server block at its host name** in `/etc/nginx/sites-available/shopsmart-support.conf`:

```nginx
# customer block
listen 80;
server_name shop.example.com;

# manager block: change "listen 8080" to port 80 and give it its host name
listen 80;
server_name manager.example.com;
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```

**4. Get the certificates.** Certbot edits both server blocks for HTTPS and adds the HTTP→HTTPS redirect:

```bash
sudo apt-get install -y certbot python3-certbot-nginx
sudo ufw allow 443/tcp
sudo certbot --nginx -d shop.example.com -d manager.example.com
sudo certbot renew --dry-run          # check that automatic renewal (a systemd timer) works
```

**5. Re-running setup.sh later** copies the plain-HTTP site back over the version certbot edited. Put your `server_name` changes in `deploy/nginx/shopsmart-support.conf` itself, and after each script run re-apply the existing certificate (no new one is requested):

```bash
sudo certbot install --nginx --cert-name shop.example.com
```

The two host names are separate cookie domains, so the two logins stay isolated here too.

---

## Removing the deployment

```bash
# Stop and remove the services
sudo systemctl disable --now shopsmart-backend shopsmart-customer shopsmart-manager
sudo rm -f /etc/systemd/system/shopsmart-backend.service \
           /etc/systemd/system/shopsmart-customer.service \
           /etc/systemd/system/shopsmart-manager.service
sudo systemctl daemon-reload

# Remove the nginx site and bring back the default page
sudo rm -f /etc/nginx/sites-enabled/shopsmart-support.conf /etc/nginx/sites-available/shopsmart-support.conf
sudo ln -sf /etc/nginx/sites-available/default /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx

# Remove the project, including data and secrets (back up data/ first if you need it)
sudo rm -rf /opt/shopsmart-support
```

To start fresh, go back to [Step 3](#step-3---copy-the-project-to-optshopsmart-support). To stop paying, **terminate** the instance and **release** the Elastic IP (EC2 console).

---

## Security checklist

- [ ] Security group: 22, 80 and 8080 are limited to **My IP**; 8000–8002 are **not** open.
- [ ] `.env` and `.env.manager` are mode `600`, owned by `ubuntu`, and never committed (`.gitignore` covers both).
- [ ] Strong, different values for `MANAGER_PASSWORD` and `CUSTOMER_DEMO_PASSWORD`.
- [ ] The manager console uses its own signing secret (`.env.manager`), so customer logins cannot open it.
- [ ] Each app has its own login cookie name (set in its systemd unit).
- [ ] The backend listens on `127.0.0.1` only (`sudo ss -tlnp | grep 8001`).
- [ ] UFW is active (`sudo ufw status`).
- [ ] The OS stays patched: re-run `sudo apt-get update && sudo apt-get upgrade -y` regularly, and keep Ubuntu's `unattended-upgrades` (on by default) enabled.
- [ ] HTTPS ([above](#optional-https-with-a-domain-name)) before anyone except you uses it.
- [ ] Set a monthly spending limit for the OpenAI key in the OpenAI dashboard.

---

## Cost notes

- **EC2:** you pay per hour while the instance is *running*. **Stop** it when you are not using it (the data on the disk is kept), and **terminate** it when you are done.
- **EBS:** the 20 GiB volume is billed while it exists, even when the instance is stopped.
- **Elastic IP:** billed hourly; release it after terminating.
- **OpenAI:** a test call per model at each backend start, one embedding run per `--reindex`, and real calls per chat message. The tests in `setup.sh` cost nothing (fake models).
- Check current prices on the AWS EC2 pricing page for your region, and set an **AWS Budget** alert.
