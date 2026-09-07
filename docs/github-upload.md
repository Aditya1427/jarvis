# Uploading Jarvis to GitHub — step by step

Goal: a **private** repo `jarvis` that becomes the single source of truth.
The Dell clones from it; the Mac pushes to it; every deploy = `git pull`.

> Privacy call: keep the repo **private** for now. The docs contain your home
> LAN topology (IPs, MAC, hostname). That's harmless-ish, but the habit of
> "private by default, public by decision" is the whole safety philosophy of
> this project. You can flip it public at v1.0 as a portfolio piece — after a
> secrets scan.

## 0. One-time git identity (on the Mac)

```bash
git --version || xcode-select --install      # installs git if missing
git config --global user.name  "Your Name"
git config --global user.email "you@example.com"   # or GitHub's noreply address
git config --global init.defaultBranch main
```

The email should match your GitHub account (Settings → Emails shows a
`…@users.noreply.github.com` address you can use to keep your real email private).

## 1. Create the empty repo on GitHub

Web: <https://github.com/new> → name `jarvis` → **Private** →
**do NOT** tick "Add a README / .gitignore / license" (ours already exist) → Create.

Or with the CLI (`brew install gh`, then `gh auth login`):

```bash
cd jarvis
gh repo create jarvis --private --source=. --remote=origin --push
# …that single command does steps 2–4 below.
```

## 2. Turn the project folder into a repo (on the Mac)

```bash
cd path/to/jarvis          # the unzipped project folder

git init -b main
git add .
git status                 # TEACHING MOMENT — read this list!
                           #   .env must NOT appear (it's git-ignored)
                           #   data/*.db, logs/*, .venv must NOT appear
git commit -m "v0.1.0: Jarvis core service — FastAPI, SQLite audit trail, deny-by-default policy, kill switch, tests"
```

## 3. Connect the remote and push

```bash
# SSH style (recommended; key must be added at github.com → Settings → SSH keys):
git remote add origin git@github.com:YOUR_USERNAME/jarvis.git

# …or HTTPS style (asks for a Personal Access Token, not your password):
# git remote add origin https://github.com/YOUR_USERNAME/jarvis.git

git push -u origin main
```

Refresh the GitHub page — the repo should show the full tree and the README.

## 4. Clone onto the Dell (the deploy path from now on)

```bash
ssh home-server
git clone https://github.com/YOUR_USERNAME/jarvis.git ~/jarvis
# private repo over HTTPS will ask for username + PAT; over SSH, add the
# Dell's key (ssh-keygen on the Dell, paste ~/.ssh/id_ed25519.pub into
# GitHub → Settings → SSH keys). Then:
cd ~/jarvis && bash scripts/bootstrap_server.sh
```

## 5. The daily loop from here on

```bash
# Mac: change code → test → commit → push
make test
git add -A && git commit -m "what changed, concretely"
git push

# Dell: pull → test → restart
ssh home-server
cd ~/jarvis && git pull && .venv/bin/pytest && sudo systemctl restart jarvis-core
curl -s http://127.0.0.1:8000/health
```

Small commits, concrete messages, tests green before push. The GitHub commit
history *is* the project's memory — that's also why the CHANGELOG and
`docs/learning-log.md` get committed with every milestone.

## Rules that keep the repo clean and safe

1. `.env` never gets committed — the `.gitignore` enforces it; `git status` verifies it.
2. No database files, logs, model weights, or backups in git (`data/`, `logs/`, `backups/` are ignored).
3. If a secret is ever committed by accident: rotate the secret FIRST (a leaked
   token stays leaked even after you delete the commit), then clean history.
4. Tag releases: `git tag v0.1.0 && git push --tags` when a blueprint version ships.
