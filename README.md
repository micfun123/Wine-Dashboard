# Wine Dashboard

Track your wine cellar. Add a wine by name and vintage, then either type in its details yourself (free) or let Claude (Haiku, with web search) look up the producer, region, grapes, drinking window, price, scores, tasting notes and food pairing. Results are cached in `data.json`, so adding more bottles of a wine you already have costs no tokens.

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp demo_data.json data.json     # optional: start with 15 demo wines
export ANTHROPIC_API_KEY=sk-ant-...
.venv/bin/python server.py      # open http://127.0.0.1:8000
```

- **Cellar**: a "Drink soon" list at the top shows wines past their window or ending in the next 3 months. Add wines, change bottle counts with − / +, set each wine as stored in the Cellar or the Fridge (and filter by it). Click a row for full details.
- **Paper form**: "Print paper form" gives an A4 sheet to fill in by hand. Photograph or scan it and use "Scan filled form": the page finds the four black corner squares, straightens the photo, and Claude reads the handwriting. You review and correct the wines before anything is added.
- **Photo of a bottle**: take a picture of a bottle (or several) and Claude reads the label. You check the name and vintage, choose how many bottles and where they're stored, then add.
- **Out of stock**: wines you've finished. Their details stay saved, so + restocks them with no lookup.
- **Dashboard**: a world map of where your bottles come from, the temperature to set your fridge to for the wines in it, and charts by country, style, location, drinking status, vintage, region, grape and drink-by year.
- **Print / PDF**: two documents, each with tick boxes for what to include:
  - **Wine menu**: an elegant restaurant-style wine list, grouped by style then country, with your own title.
  - **Stock list**: an inventory table you can sort or group, with a blank "Count" column for stocktakes. Choose "Out of stock" to print a reorder list.
- **Guest menu** (`/guest`): a read-only list of every wine in stock, with when each is at its best, to share. To let guests on your Wi-Fi open it, start with `HOST=0.0.0.0 .venv/bin/python server.py`; the server prints the link. Other devices can only see the guest menu. Everything else (the admin page, adding wines, changing stock) works only from this computer.

Without `ADMIN_PASSWORD`, the admin side works only from this computer, and requests through a proxy or tunnel are refused. Set `ADMIN_PASSWORD=...` to enable the login page instead.

## Deploy

Pushes run the tests and, if they pass, deploy through GitHub Actions (`.github/workflows/deploy.yml`):

- **`qa`** → https://demo.keepandcellar.uk (your cellar, used as the demo; the old wine.michaelrbparker.com address redirects there). Merge changes into `qa` first and try them here.
- **`main`** → https://parkers.keepandcellar.uk (the second cellar; the old parkers-wine.michaelrbparker.com address redirects there). Merge `qa` into `main` once you're happy.


- **Server layout:** a `wine` user owns `/srv/wine-dashboard` (`app-qa/` and `app/` hold the `qa` and `main` code, plus `data/`, `venv/` and `env`), and the `qa` app runs as the `wine-dashboard` systemd service on 127.0.0.1:8000 (a drop-in points it at `app-qa/`). nginx sits in front and Cloudflare provides HTTPS.
- **Access:** the admin pages need you to sign in at `/login`. The session cookie lasts 30 days, and changing the password logs everyone out. `/guest` is public and read-only.
- **Secrets** (GitHub → Settings → Secrets): `DEPLOY_SSH_KEY` (can log in only as `wine`, which can only restart this service), `DEPLOY_HOST`, `DEPLOY_KNOWN_HOSTS`, `ANTHROPIC_API_KEY`, `ADMIN_PASSWORD` and `MUM_ADMIN_PASSWORD`. Change one with `gh secret set <NAME>`, then re-run the workflow (`gh workflow run deploy.yml`). A deploy without `ADMIN_PASSWORD` is refused.
- **Server data:** deploys never touch `data/data.json`. The first deploy seeds it from `demo_data.json`.
- **Second cellar:** https://parkers.keepandcellar.uk runs the `main` code for another person, with its own data (`data/mum.json`, starts empty) and password (`MUM_ADMIN_PASSWORD` secret). It runs from `app/` as the `wine-dashboard-mum` service on 127.0.0.1:8001, which reads `/srv/wine-dashboard/env-mum` on top of `env`. Its nginx site (`/etc/nginx/sites-available/parkers-wine`) and the qa one (`/etc/nginx/sites-available/wine.michaelrbparker.com`) serve them on 443 with a self-signed certificate, because Cloudflare uses "Full" mode on keepandcellar.uk, and redirect the old addresses and plain HTTP to them.

`data.json` is git-ignored. Back it up, because it holds your cellar and every lookup. Delete it to start from an empty cellar. Run tests with `.venv/bin/python test_server.py` and `node test_scan.js`.
