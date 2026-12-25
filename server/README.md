# Dobby on the home server

Dobby is a background job. Tag a repo `dobby` on GitHub, then label an issue there `dobby` too. Within about a minute the server starts on it with the local model, and it opens a draft pull request. It never merges, and it only makes outbound connections.

## Install

You need Linux with systemd, Docker, git and Python 3, and [muse-glimmer-3090](https://github.com/bgeneto/muse-glimmer-3090) running in `~/Work/muse-glimmer-3090`.

```bash
git clone https://github.com/harshav17/dobby ~/Work/dobby
sudo bash ~/Work/dobby/server/install.sh --gh
```

`--gh` uses your GitHub CLI login (`gh auth login`), which can usually reach every repo you can. For narrower access, leave `--gh` out and paste a [fine-grained token](https://github.com/settings/personal-access-tokens/new) with read and write on Contents, Issues and Pull requests.

## Change it

Settings are in [`config.env`](config.env). Change them, or any code here, through a pull request. A merge does not touch the running Dobby. To put the merged version live, run this on the server:

```bash
bash ~/Work/dobby/server/update.sh
```

If it breaks him, go back to the version that ran before:

```bash
bash ~/Work/dobby/server/update.sh --back
```

That stays in place until you update again. The login is kept either way, and an issue he was working on goes back in the queue.

**Dobby can work on this repo too**, by the same rules as any other: you label an issue, he opens a draft pull request, and you merge. `update.sh` only installs what is on `main`, so his unmerged changes never reach the running Dobby. Read his changes to `server/` closely, because the installer runs as administrator.

| On the server | What it is |
|---|---|
| `/opt/issue-agent/config.env` | The live settings, readable by anyone on the server |
| `/opt/issue-agent/*.py` | The live code |
| `/opt/issue-agent/VERSION` | The commit that is running; `PREVIOUS` is the one before |
| `/etc/issue-agent.env` | The GitHub login, the model's API key and whose issues he takes; administrator only, never in this repo |

## Use it

1. On the repo's GitHub page, click the gear next to About and add the topic `dobby`. Forks also need Issues turned on in the repo's settings.
2. Write an issue and add the `dobby` label. The labels appear about a minute after you tag the repo.

| Label | Meaning |
|---|---|
| `dobby` | You add this to queue an issue |
| `dobby-working` | It is being worked on |
| `dobby-done` | There is a draft pull request or an answer to read |
| `dobby-stuck` | It needs you; the reason is in a comment |

To ask for changes, comment on the issue or its pull request, then put the `dobby` label back on the issue. To stop it for a repo, remove the topic.

## How it fits together

- **Model server:** Muse Glimmer 1.5 on llama.cpp, in Docker.
- **The service** (`dobby/`): holds the GitHub token and works on one job at a time.
- **Worker:** a throwaway container where Pi writes the code. It gets a copy of the repo but no GitHub token, and hands back a patch.

The service has three parts:

| File | Job |
|---|---|
| `dobby/github.py` | Where work comes from and where results go: issues in, draft pull requests out |
| `dobby/runner.py` | Runs one job with the model in the container: a checkout and a prompt in, a summary and a patch out |
| `dobby/main.py` | The loop that takes the next job from a source and hands it to the runner |

### Where new things plug in

Today Dobby only turns GitHub issues into pull requests. The plan is a personal agent that also chats, remembers, runs on a schedule and uses other apps. None of that is built yet.

- **New kinds of work**, such as coding jobs sent from a chat or a schedule: add a source next to `github.py` and list it in `main()`. `main.py` says what a source and a job must provide. The loop and the runner stay as they are.
- **Chat, memory and connected apps:** [Hermes Agent](https://github.com/NousResearch/hermes-agent) is the likely base. It would run beside this service in its own container, use the same model server, and hand over coding work by opening an issue labelled `dobby`. This service would keep the GitHub login that pushes code.
- **One graphics card:** the model server takes two conversations at once, so one coding job and one chat fit together.

## What to know about safety

- It reads only issues and comments you wrote. On a public repo, strangers can't give it instructions. If you label someone else's issue, it declines and says so.
- The service could write to every repo its token covers. It only touches tagged ones that you own, and the model never sees the token.
- The token can push, so protect your main branch if you want GitHub itself to enforce "no direct changes".
- The worker can reach the internet, because most projects install packages, and your home network.
- Your CI runs on the agent's branches with whatever secrets it normally gets.
- The `issue-agent` system user can control Docker, which amounts to root on the server. Don't use it for anything else.

## Look after it

- **See what it's doing:** `journalctl -u issue-agent -f`
- **Pause or resume:** `sudo systemctl stop issue-agent`, `sudo systemctl start issue-agent`
- **See the live settings:** `cat /opt/issue-agent/config.env`
- **Restarts:** an interrupted issue goes back in the queue.
- **New token or GitHub login:** `sudo rm /etc/issue-agent.env`, then run the installer again, with `--gh` for the GitHub CLI.
- **Toolchains:** the worker has Node 24, Python 3, uv and C/C++ build tools. Add others to `worker/Dockerfile`, then run the installer again.
- **Remove it:** `sudo systemctl disable --now issue-agent`
