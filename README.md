# NSE Result Screener — GitHub Pages + Actions

A fully free, browser-accessible live screener. No server to run yourself.

**How it works:**
- `.github/workflows/scan.yml` — GitHub Actions runs `scripts/scan.py` every 15 min during market hours (free, runs on GitHub's servers)
- `scripts/scan.py` — fetches NSE result announcements, extracts financials from PDFs, scores candidates, writes results to `data/candidates.json`
- `index.html` — static dashboard, reads `data/candidates.json` and displays it. This is what GitHub Pages serves.

Because the scan runs on GitHub's servers (not in your browser), there's no CORS
problem — the browser page only ever reads a plain JSON file sitting in the same
repo, which any static site can do.

## Setup (5 steps)

1. **Create a new GitHub repo** (public or private — Pages works with both on paid plans; public repos get free Pages)

2. **Upload all these files**, keeping the folder structure exactly as-is:
   ```
   your-repo/
   ├── .github/workflows/scan.yml
   ├── data/candidates.json
   ├── data/history.json
   ├── scripts/scan.py
   ├── index.html
   ├── requirements.txt
   └── .gitignore
   ```

3. **Enable GitHub Pages**
   - Repo → Settings → Pages
   - Source: "Deploy from a branch"
   - Branch: `main`, folder: `/ (root)`
   - Save. Your dashboard will be live at `https://yourusername.github.io/your-repo/`

4. **Enable Actions permissions**
   - Repo → Settings → Actions → General → Workflow permissions
   - Select "Read and write permissions" (needed so the workflow can commit results back)

5. **Trigger the first run**
   - Repo → Actions tab → "NSE Result Scanner" → "Run workflow"
   - After it finishes (~1–2 min), refresh your GitHub Pages URL — you'll see live data

After that, it runs automatically every 15 minutes on its own, Mon–Fri during market hours (03:30–12:30 UTC ≈ 9:00 AM–6:00 PM IST). You can change the schedule in `scan.yml`.

## Known limitations

- **NSE has no official public API** — this uses the same endpoint nseindia.com's own site calls. GitHub Actions' IP ranges can occasionally get rate-limited; if scans start failing, check the Actions log first.
- **PDF parsing is keyword-based** — unusual result-PDF layouts may return missing fields (skipped, not guessed).
- **Sector average P/E is a proxy** (stock's own trailing P/E from yfinance) — swap in your own `sector_mapping.csv` peer-basket average in `scan.py`'s `get_trend_and_valuation()` for real sector comparison.
- Free GitHub accounts get 2,000 Actions minutes/month — a 15-min schedule during market hours uses well under that.
