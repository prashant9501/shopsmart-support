# ShopSmart Customer Support: Multi-Agent System (LangGraph + FastAPI + Chainlit)

A deployable version of **Lab 6.1 / Project 2**, the ShopSmart customer-support multi-agent system.

- **Backend (FastAPI)** holds the LangGraph graph: supervisor, quick answer, 4 specialists, human review (HITL) and formatter.
- **Customer chat (Chainlit, port 8000)**: customers log in with their `customer_id` and chat. Chat history is saved.
- **Manager console (Chainlit, port 8002 locally, 8080 on EC2)**: a manager reviews escalated tickets and adds notes.

```
Customer browser ──► customer_app.py (:8000) ──┐
                                               ├──► FastAPI backend (127.0.0.1:8001) ──► OpenAI
Manager browser  ──► manager_app.py  (:8002) ──┘        │
                                                         ├── data/chroma/          policy vectors (ChromaDB)
                                                         ├── data/checkpoints.db   LangGraph memory + paused tickets
                                                         └── data/support.db       sessions, turns, escalation queue
customer_app.py keeps its own chat history in data/chainlit_customer.db
```

---

## 🚀 Getting Started

These instructions are for Windows users running VSCode with PowerShell or Command Prompt.
The EC2 (Ubuntu 24.04 LTS) steps come after the local setup.

### 1. Prerequisites (Python 3.12)

This project is optimized for Python 3.12. If you do not have it installed, open your terminal and install it with the Windows Package Manager (`winget`):

```
winget install -e --id Python.Python.3.12
```

Note: You may need to restart your terminal or VSCode after installation.

### 2. Create and Activate the Virtual Environment

Get the code (skip this if you already have the folder):

```
git clone https://github.com/prashant9501/shopsmart-support.git
cd shopsmart-support
```

Go to the root folder of the project (`shopsmart-support`, the folder that contains `config.yaml` and `requirements.txt`).

Create the environment with the Python launcher so it uses version 3.12:

```
py -3.12 -m venv .venv
```

Activate the environment:

* If using PowerShell:

  ```
  .\.venv\Scripts\Activate.ps1
  ```

  (If you get an execution policy error, run `Set-ExecutionPolicy RemoteSigned -Scope CurrentUser` first.)

* If using Command Prompt (cmd):

  ```
  .\.venv\Scripts\activate.bat
  ```

You should now see `(.venv)` at the start of your terminal prompt.

### 3. Install Dependencies

With the virtual environment active, install the packages. Run this from the project root, where `requirements.txt` lives:

```
pip install -r requirements.txt
```

### 4. Create your `.env` file (secrets only)

Copy the template and fill in the five values:

```
copy .env.example .env
```

| Key | What to put |
|---|---|
| `OPENAI_API_KEY` | Your OpenAI key (must have access to gpt-6-luna and gpt-6.1-terra) |
| `MANAGER_TOKEN` | Any long random string. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `MANAGER_PASSWORD` | Password for the manager console (username is `manager`) |
| `CUSTOMER_DEMO_PASSWORD` | One shared password for all demo customers (username is the customer ID) |
| `CHAINLIT_AUTH_SECRET` | Generate with `chainlit create-secret` and paste the value |

All other settings (models, chunking, ports, escalation rules, history length) are in **`config.yaml`**. That file is committed to git, so never put a secret in it.

### 5. Run the tests (bug fixes first)

The tests use fake models, so they cost nothing and need no API key:

```
pytest
```

You should see `23 passed`. They check the three notebook bug fixes (see "What changed from the notebook" below), the full human-review flow, that a paused ticket survives a restart, and that the manager console refuses a customer's login.

### 6. Build the policy index (once)

```
python -m scripts.ingest_policies
```

This splits `data/policies.md` using the chunking settings in `config.yaml`, embeds the chunks, and saves them to `data/chroma/`. Run it again only when `policies.md` or the chunking settings change.

### 7. Start the three processes (three terminals)

Open three terminals in VSCode (`Terminal → New Terminal`), go to the project root in each, and **activate `.venv` in each one** (step 2).

**Terminal 1: backend**

```
python -m backend.main --reload
```

Check it: open http://127.0.0.1:8001/api/v1/health. `"status": "ok"` means the policy index exists, the database works and both models answered. The interactive API docs are at http://127.0.0.1:8001/docs.

**Terminal 2: customer chat**

```
chainlit run frontend/customer_app.py --host 127.0.0.1 --port 8000 -w
```

**Terminal 3: manager console**

```
chainlit run frontend/manager_app.py --host 127.0.0.1 --port 8002 -w
```

### 8. Try it

1. Open http://localhost:8000 and log in as **`CUST-0001`** (John Smith, bronze) with your `CUSTOMER_DEMO_PASSWORD`.
   - Ask: `Hi, I ordered a Bluetooth Speaker last week. Order ORD-00002. Has it been delivered?` → quick-answer path, no LLM lookup.
   - Then ask: `Thanks for checking. Actually, I want to return it. The speaker has a buzzing sound.` → the returns specialist still knows ORD-00002 (bug fix 3).
2. Log out and log in as **`CUST-0010`** (Mary Thomas, platinum). Ask: `Where is my order ORD-00073?` → the chat says a manager is reviewing it.
3. Open http://localhost:8002 and log in as **`manager`** with your `MANAGER_PASSWORD`. Click **Review WEB-…**, read the ticket, type your notes (for example `Offer a 10% discount on the next order and share the tracking details`).
4. Within 10 seconds Mary's chat shows the reply written from your notes.
5. Close Mary's tab, reopen http://localhost:8000 and pick the chat from the history sidebar. It reopens with its messages and agent memory.

Customer IDs to try: `CUST-0001` … `CUST-0010` (only `CUST-0010` is platinum).

### 9. Optional: routing accuracy check (uses the real model)

```
python -m scripts.evaluate_routing
```

It classifies the first 20 sample tickets, prints the accuracy per category, and prints **PASS/FAIL** for whether platinum ticket `TKT-00008` now goes to a human.

---

## ☁️ Deploying to EC2 (Ubuntu 24.04 LTS, Python 3.12)

The full, step-by-step guide is **[EC2_DEPLOYMENT.md](EC2_DEPLOYMENT.md)**. In short:

1. Launch an **Ubuntu Server 24.04 LTS** instance (t3.medium, 20 GiB). Do not use 26.04: its Python 3.14 is too new for Chainlit 2.12. In the security group, open **22, 80 and 8080 to My IP only**.
2. Copy the project to **`/opt/shopsmart-support`**: `git clone https://github.com/prashant9501/shopsmart-support.git /opt/shopsmart-support` (or `scp` an archive).
3. Run `sudo bash deploy/setup.sh`. The first run installs everything, then stops and asks for the three secrets you must type (`OPENAI_API_KEY`, `MANAGER_PASSWORD`, `CUSTOMER_DEMO_PASSWORD`) in `.env`. It generates the random ones itself.
4. Run `sudo bash deploy/setup.sh` again. It runs the tests, builds the policy index, installs and starts the three systemd services and nginx, enables the firewall and checks that everything answers.
5. Open `http://<EC2 public IP>/` (customer chat) and `http://<EC2 public IP>:8080/` (manager console).

To deploy new code later, copy it in and run `sudo bash deploy/setup.sh` again.

---

## 📁 Project structure

```
shopsmart-support/
├── config.yaml             # ALL project settings (committed): models, chunking, retrieval, rules, paths, ports
├── .env.example            # names of the 5 secrets (committed, empty values)
├── .env                    # your real secrets (git-ignored, you create it)
├── .env.manager            # EC2 only: manager console's own signing secret (git-ignored, setup.sh creates it)
├── .gitattributes          # keeps .sh/.service/.conf files LF even on Windows
├── requirements.txt        # one list for all three processes (tested versions)
├── pytest.ini
├── data/                   # 4 JSON files + policies.md; generated: chroma/, *.db
├── backend/
│   ├── settings.py         # loads + validates config.yaml and .env
│   ├── data_store.py       # JSON files -> lookup dicts               (notebook S4)
│   ├── pii_redaction.py    # redact_pii / restore_pii                   (S5)
│   ├── policy_retriever.py # ChromaDB policy search                     (S6)
│   ├── tools.py            # the 10 tools                               (S9)
│   ├── agents.py           # 4 specialists (prompts live here)          (S12)
│   ├── graph.py            # state, classifier, nodes, routing + the 3 bug fixes (S7-S16)
│   ├── support_store.py    # sessions, turns, escalations tables (SQLite)
│   ├── ticket_service.py   # run a message, detect the pause, resume    (S18)
│   ├── schemas.py          # API request/response models
│   └── main.py             # FastAPI app (python -m backend.main)
├── frontend/
│   ├── frontend_config.py  # reads config.yaml + .env for the Chainlit apps
│   ├── api_client.py       # HTTP calls to the backend (shared)
│   ├── customer_app.py     # customer chat: login, history, resume, 10 s polling
│   └── manager_app.py      # manager console: queue, ticket context, notes
├── scripts/
│   ├── ingest_policies.py  # policies.md -> ChromaDB (run once)
│   └── evaluate_routing.py # 20-ticket routing accuracy + TKT-00008 check (S25)
├── tests/                  # 23 tests with fake models (no API cost)
├── EC2_DEPLOYMENT.md        # step-by-step EC2 deployment guide
└── deploy/
    ├── setup.sh            # one-shot, re-runnable EC2 installer (sudo bash deploy/setup.sh)
    ├── nginx/shopsmart-support.conf
    └── systemd/            # backend, customer, manager services
```

## 🔌 API (prefix `/api/v1`)

| Method + path | Caller | What it does |
|---|---|---|
| `GET /health` | you, monitoring | Policy chunks, database check, model check from start-up |
| `GET /customers/{customer_id}` | customer app login | First name and tier; 404 if unknown |
| `POST /sessions` | customer app | Create or reopen a chat (`thread_id` = Chainlit thread id) |
| `POST /sessions/{thread_id}/messages` | customer app | Run the graph: `answered` or `pending_review` (409 while a review is pending) |
| `GET /sessions/{thread_id}/status` | customer app (polling) | `idle`, `pending_review`, or `answered` with the reviewed reply |
| `GET /sessions/{thread_id}/messages` | anyone local | Customer turns and replies from `support.db` |
| `GET /escalations?status=pending` | manager console | The review queue (needs `X-Manager-Token`) |
| `GET /escalations/{thread_id}` | manager console | The paused ticket's context (needs token) |
| `POST /escalations/{thread_id}/resume` | manager console | Resume with `manager_notes`; the formatter writes the reply (needs token) |

## 🛠️ What changed from the notebook

| Change | Why |
|---|---|
| **Bug 1:** the classifier now receives the customer tier, and the prompt has a platinum rule | In the notebook, TKT-00008 (platinum) was rated "low", so human review never ran |
| **Bug 2:** the specialist reply is the last AI message with no tool calls | The notebook returned a raw tool output (e.g. policy chunks) instead of the agent's answer |
| **Bug 3:** specialists receive the last `history_turns` (6) customer messages | Follow-ups like "I want to return it" lost the order number |
| FAISS → ChromaDB on disk | No embedding cost on every restart |
| `InMemorySaver` → SQLite checkpointer | Paused tickets and chat memory survive restarts |
| `InMemoryStore` removed | It was never used by any node |
| Formatter output passes through `restore_pii` | The notebook described this but never called it |
| "buzzing" and "faulty" count as defects in `calculate_refund` | The multi-turn demo's buzzing speaker now gets a full refund |
| All settings in `config.yaml`, secrets in `.env` | One reviewed place for tuning values |

## ⚙️ Tuning (config.yaml)

- **Send every platinum ticket to a human:** set `escalation.platinum_priorities: [low, medium, high, critical]`.
- **More or less follow-up context:** change `conversation.history_turns`.
- **Different chunking:** change `chunking.*`, then re-run `python -m scripts.ingest_policies`.
- **Skip the start-up model check:** set `models.check_models_on_start: false`.

## ❓ Troubleshooting

| Symptom | Fix |
|---|---|
| `Missing secrets in .env: ...` | Copy `.env.example` to `.env` and fill in the listed keys |
| Health shows `"policy_chunks": 0` | Run `python -m scripts.ingest_policies` |
| Health shows a model `error` | Check `OPENAI_API_KEY` and the model names in `config.yaml` |
| Customer login fails | Username must be a real ID (`CUST-0001`…`CUST-0010`); check `CUSTOMER_DEMO_PASSWORD`; the backend must be running |
| "A support manager is reviewing your request" on every message | That chat has a pending review; resolve it in the manager console or start a new chat |
| `database is locked` | Run the backend with exactly one worker (the default here) |
| Chainlit page loads but never connects on EC2 | The nginx config must pass the WebSocket `Upgrade` headers (already in `deploy/nginx`) |
| Any other EC2 problem | See the Troubleshooting table in [EC2_DEPLOYMENT.md](EC2_DEPLOYMENT.md#troubleshooting) |
