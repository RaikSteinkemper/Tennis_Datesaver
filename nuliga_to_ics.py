#!/usr/bin/env python3
"""
nuLiga TVM → ICS Kalender
==========================
Installation:  pip3 install requests beautifulsoup4 icalendar
Starten:       python3 nuliga_kalender.py
Browser:       http://localhost:8765
"""

import json, re, uuid, threading, webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from icalendar import Calendar, Event

UA   = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15"
PORT = 8765

# ─── Scraper ──────────────────────────────────────────────────────────────────

def scrape_team_page(url: str) -> dict:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text, "html.parser")

    # Vereins- und Mannschaftsname aus der Info-Tabelle
    club_name = ""
    team_name = ""
    for row in soup.select("table tr"):
        cells = row.find_all(["th","td"])
        if len(cells) < 2:
            continue
        key = cells[0].get_text(strip=True)
        val = cells[1].get_text(" ", strip=True)
        if "Verein" in key and not club_name:
            club_name = val.split("  ")[0].strip()
            club_name = re.sub(r"\s*\(\d+\)\s*", " ", club_name).strip()
        if key == "Mannschaft" and not team_name:
            team_name = val.strip()

    if not team_name:
        h1 = soup.find("h1")
        team_name = h1.get_text(strip=True) if h1 else url

    # Kategorie aus H1 extrahieren: "Herren 1", "Damen 40", "Junioren 18", etc.
    # H1-Format: "SV Blau-Weiss Hand (4232) Herren 1, Sommer 2026"
    category = ""
    h1 = soup.find("h1")
    if h1:
        h1_text = h1.get_text(strip=True)
        cat_m = re.search(
            r"\b(Herren|Damen|Junioren|Juniorinnen|Mixed|Knaben|Mädchen)[\s\d]*",
            h1_text, re.IGNORECASE
        )
        if cat_m:
            category = cat_m.group(0).strip().rstrip(",")

    matches = []

    for row in soup.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 6:
            continue
        texts = [c.get_text(" ", strip=True) for c in cells]

        # Datum muss in Zelle 1 stehen (Format TT.MM.JJJJ)
        date_m = re.search(r"(\d{2}\.\d{2}\.\d{4})", texts[1])
        if not date_m:
            continue
        date_str = date_m.group(1)
        time_m   = re.search(r"(\d{2}:\d{2})", texts[1])
        time_str = time_m.group(1) if time_m else "09:00"

        # Zelle 4 = Heimmannschaft, Zelle 5 = Gastmannschaft
        home_cell = cells[4]
        away_cell = cells[5]

        home_text = home_cell.get_text(strip=True)
        away_text = away_cell.get_text(strip=True)

        if not home_text or not away_text:
            continue

        # Heim/Auswärts-Logik:
        # Die EIGENE Mannschaft hat in ihrer Zelle KEINEN <a href="teamPortrait">-Link.
        # Der GEGNER hat immer einen solchen Link.
        home_has_link = bool(home_cell.find("a", href=lambda h: h and "teamPortrait" in h))
        away_has_link = bool(away_cell.find("a", href=lambda h: h and "teamPortrait" in h))

        if not home_has_link and away_has_link:
            # Eigene Mannschaft ist zu Hause
            is_home  = True
            own_name = home_text
            opponent = away_text
        elif home_has_link and not away_has_link:
            # Eigene Mannschaft ist Gast
            is_home  = False
            own_name = away_text
            opponent = home_text
        else:
            # Fallback: beide oder keiner hat Link → String-Vergleich
            t_check  = team_name[:10].lower()
            is_home  = t_check in home_text.lower()
            own_name = team_name
            opponent = away_text if is_home else home_text

        try:
            dt = datetime.strptime(f"{date_str} {time_str}", "%d.%m.%Y %H:%M")
            dt = dt.replace(tzinfo=timezone(timedelta(hours=2)))  # MESZ
        except ValueError:
            continue

        matches.append({
            "date":     date_str,
            "time":     time_str,
            "home":     home_text,
            "away":     away_text,
            "is_home":  is_home,
            "opponent": opponent,
            "own":      own_name,
            "team":     team_name,
            "club":     club_name,
            "category": category,
        })

    return {
        "team_name": team_name,
        "club_name": club_name,
        "category":  category,
        "matches":   matches,
        "url":       url,
    }


def build_ics(all_matches: list) -> bytes:
    cal = Calendar()
    cal.add("prodid",         "-//TVM Kalender//DE")
    cal.add("version",        "2.0")
    cal.add("x-wr-calname",   "Tennis Spielplan")
    cal.add("x-wr-timezone",  "Europe/Berlin")

    for m in all_matches:
        ev   = Event()
        art  = "Heimspiel" if m["is_home"] else "Auswärtsspiel"
        flag = "🏠" if m["is_home"] else "✈️"
        cat  = m.get("category", "")
        cat_label = " [" + cat + "]" if cat else ""
        ev.add("summary", flag + " " + m["team"] + " vs. " + m["opponent"] + cat_label + " (" + art + ")")
        dt  = datetime.strptime(m["date"] + " " + m["time"], "%d.%m.%Y %H:%M")
        dt  = dt.replace(tzinfo=timezone(timedelta(hours=2)))
        ev.add("dtstart", dt)
        ev.add("dtend",   dt + timedelta(hours=4))
        desc = art + "\n"
        if cat:
            desc += "Kategorie:  " + cat + "\n"
        desc += "Heim:       " + m["home"] + "\n"
        desc += "Gast:       " + m["away"] + "\n"
        desc += "Mannschaft: " + m["team"]
        ev.add("description", desc)
        ev.add("uid", str(uuid.uuid4()))
        cal.add_component(ev)
    return cal.to_ical()


# ─── HTML ─────────────────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>TVM Kalender</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f0efe9;color:#1a1a12;min-height:100vh}
.wrap{max-width:780px;margin:0 auto;padding:2.5rem 1.25rem 5rem}
h1{font-size:1.55rem;font-weight:700;letter-spacing:-.03em;margin-bottom:.2rem}
.lead{font-size:.875rem;color:#999;margin-bottom:2rem}
.card{background:#fff;border:1px solid #e2e0d8;border-radius:14px;padding:1.375rem;margin-bottom:1rem}
.lbl{font-size:.68rem;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#bbb;margin-bottom:.6rem}
.hint{font-size:.8rem;color:#bbb;margin-bottom:.75rem;line-height:1.5}
textarea{width:100%;height:140px;padding:.75rem .9rem;border:1.5px solid #ddd;border-radius:10px;font-size:.82rem;font-family:monospace;resize:vertical;outline:none;background:#fafaf7;line-height:1.7;transition:border-color .15s}
textarea:focus{border-color:#1a1a12;background:#fff}
textarea::placeholder{color:#ccc}
.actions{display:flex;gap:8px;margin-top:.75rem;flex-wrap:wrap;align-items:center}
button{padding:.6rem 1.2rem;border:1.5px solid #1a1a12;border-radius:9px;font-size:.875rem;font-weight:600;cursor:pointer;background:#1a1a12;color:#fff;transition:opacity .15s}
button:hover{opacity:.8}
button:disabled{opacity:.3;cursor:default}
.spin{display:none;width:18px;height:18px;border:2px solid #ddd;border-top-color:#555;border-radius:50%;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.msg{font-size:.82rem;color:#888}
.err-msg{font-size:.82rem;color:#c00}
.team-card{background:#fff;border:1px solid #e2e0d8;border-radius:14px;padding:1.25rem;margin-bottom:.75rem}
.team-header{display:flex;align-items:flex-start;justify-content:space-between;margin-bottom:.75rem;gap:1rem}
.team-title{font-weight:600;font-size:.9375rem;line-height:1.3}
.team-sub{font-size:.78rem;color:#aaa;margin-top:2px}
.badge{display:inline-block;font-size:.7rem;font-weight:700;padding:3px 10px;border-radius:20px}
.badge-ok{background:#e4f3de;color:#237020}
.badge-err{background:#fde8e8;color:#a00}
.badge-empty{background:#f0ede6;color:#aaa}
table{width:100%;border-collapse:collapse;font-size:.855rem}
th{text-align:left;font-size:.67rem;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:#bbb;padding:0 .5rem .5rem;border-bottom:1px solid #eae8e0}
td{padding:.45rem .5rem;border-bottom:1px solid #f2f0e8;vertical-align:middle}
tr:last-child td{border:none}
.h{display:inline-block;background:#d8ebfc;color:#1148a0;font-size:.69rem;font-weight:700;padding:2px 8px;border-radius:20px}
.a{display:inline-block;background:#fde8cc;color:#8a4200;font-size:.69rem;font-weight:700;padding:2px 8px;border-radius:20px}
.opp{font-weight:500}
.dim{color:#bbb;font-size:.8rem;padding:.5rem 0}
#sec-results{display:none}
#sec-export{display:none}
.export-card{background:#fff;border:1px solid #e2e0d8;border-radius:14px;padding:1.375rem}
.import-hint{font-size:.78rem;color:#bbb;margin-top:.75rem;line-height:1.6}
</style>
</head>
<body>
<div class="wrap">
  <h1>TVM Kalender-Manager</h1>
  <p class="lead">URLs der Mannschaftsseiten einfügen · Spielplan prüfen · ICS exportieren</p>

  <div class="card">
    <div class="lbl">Mannschafts-URLs</div>
    <div class="hint">Eine URL pro Zeile. Die URLs findest du auf tvm.liga.nu bei deiner Mannschaft in der Adresszeile des Browsers.</div>
    <textarea id="urls" placeholder="https://tvm.liga.nu/cgi-bin/WebObjects/nuLigaTENDE.woa/wa/teamPortrait?team=3588238&championship=TVM+Sommer+2026
https://tvm.liga.nu/cgi-bin/WebObjects/nuLigaTENDE.woa/wa/teamPortrait?team=3591181&championship=TVM+Sommer+2026"></textarea>
    <div class="actions">
      <button id="btn-load" onclick="load()">Spielpläne laden</button>
      <div class="spin" id="spin-load"></div>
      <span class="msg" id="msg-load"></span>
    </div>
  </div>

  <div id="sec-results"></div>

  <div id="sec-export">
    <div class="export-card">
      <div class="lbl">Export</div>
      <div class="actions">
        <button onclick="doExport()" id="btn-exp">ICS-Datei herunterladen</button>
        <div class="spin" id="spin-exp"></div>
        <span class="msg" id="msg-exp"></span>
      </div>
      <p class="import-hint">
        <strong>Google Calendar:</strong> calendar.google.com → Einstellungen ⚙ → Importieren<br>
        <strong>Apple Calendar:</strong> Doppelklick auf die .ics-Datei<br>
        <strong>Outlook:</strong> Datei → Öffnen und Exportieren → Importieren → iCalendar
      </p>
    </div>
  </div>
</div>

<script>
let allMatches = [];

function parseUrls() {
  return document.getElementById('urls').value
    .split('\n')
    .map(s => s.trim())
    .filter(s => s.length > 0 && s.startsWith('http'));
}

async function load() {
  const urls = parseUrls();
  if (!urls.length) {
    document.getElementById('msg-load').textContent = 'Bitte mindestens eine URL eingeben.';
    return;
  }

  const btn   = document.getElementById('btn-load');
  const spin  = document.getElementById('spin-load');
  const msg   = document.getElementById('msg-load');
  btn.disabled = true;
  spin.style.display = 'block';
  msg.textContent = `Lade ${urls.length} Seite(n) …`;
  document.getElementById('sec-results').style.display = 'none';
  document.getElementById('sec-export').style.display  = 'none';
  allMatches = [];

  try {
    const res  = await fetch('/api/load', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({urls})
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    renderResults(data.teams);
    msg.textContent = '';
  } catch(e) {
    msg.innerHTML = `<span class="err-msg">${e.message}</span>`;
  }
  btn.disabled = false;
  spin.style.display = 'none';
}

function renderResults(teams) {
  let html = '';
  allMatches = [];

  teams.forEach(t => {
    allMatches.push(...(t.matches || []));

    let badge;
    if (t.error)                badge = `<span class="badge badge-err">Fehler</span>`;
    else if (!t.matches.length) badge = `<span class="badge badge-empty">Keine Spiele</span>`;
    else                        badge = `<span class="badge badge-ok">${t.matches.length} Spiel${t.matches.length !== 1 ? 'e' : ''}</span>`;

    html += `<div class="team-card">
      <div class="team-header">
        <div>
          <div class="team-title">${t.team_name || 'Unbekannte Mannschaft'}</div>
          <div class="team-sub">${t.club_name || ''}</div>
        </div>
        ${badge}
      </div>`;

    if (t.error) {
      html += `<div class="err-msg">${t.error}</div>`;
    } else if (!t.matches.length) {
      html += `<div class="dim">Keine Spiele gefunden – möglicherweise noch nicht eingetragen.</div>`;
    } else {
      html += `<table>
        <thead><tr>
          <th>Datum</th><th>Zeit</th><th>Art</th><th>Gegner</th><th>Kategorie</th>
        </tr></thead><tbody>`;
      t.matches.forEach(m => {
        const tag = m.is_home
          ? '<span class="h">Heim</span>'
          : '<span class="a">Auswärts</span>';
        html += `<tr>
          <td>${m.date}</td>
          <td>${m.time}</td>
          <td>${tag}</td>
          <td class="opp">${m.opponent}</td>
          <td class="dim">${m.category || ''}</td>
        </tr>`;
      });
      html += '</tbody></table>';
    }
    html += '</div>';
  });

  const sec = document.getElementById('sec-results');
  sec.innerHTML = html;
  sec.style.display = 'block';

  if (allMatches.length > 0) {
    document.getElementById('sec-export').style.display = 'block';
    document.getElementById('msg-exp').textContent =
      `${allMatches.length} Spiel${allMatches.length !== 1 ? 'e' : ''} aus ${teams.length} Mannschaft${teams.length !== 1 ? 'en' : ''} bereit.`;
  }
}

async function doExport() {
  const btn  = document.getElementById('btn-exp');
  const spin = document.getElementById('spin-exp');
  const msg  = document.getElementById('msg-exp');
  btn.disabled = true;
  spin.style.display = 'block';

  try {
    const res  = await fetch('/api/export', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({matches: allMatches})
    });
    const blob = await res.blob();
    const a    = document.createElement('a');
    a.href     = URL.createObjectURL(blob);
    a.download = 'tennis_spielplan.ics';
    a.click();
    msg.textContent = `${allMatches.length} Spiele exportiert ✓`;
  } catch(e) {
    msg.innerHTML = `<span class="err-msg">${e.message}</span>`;
  }
  btn.disabled = false;
  spin.style.display = 'none';
}
</script>
</body>
</html>"""


# ─── HTTP Server ──────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send_json(self, data, code=200):
        b = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(b))
        self.end_headers()
        self.wfile.write(b)

    def send_bytes(self, data, ct, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", len(data))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n)) if n else {}

    def do_GET(self):
        self.send_bytes(HTML.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            b = self.body()
            if path == "/api/load":
                results = []
                for url in b.get("urls", []):
                    try:
                        results.append(scrape_team_page(url))
                    except Exception as e:
                        results.append({
                            "team_name": url, "club_name": "",
                            "matches": [], "url": url, "error": str(e)
                        })
                self.send_json({"teams": results})

            elif path == "/api/export":
                self.send_bytes(
                    build_ics(b.get("matches", [])),
                    "text/calendar; charset=utf-8",
                    "tennis_spielplan.ics"
                )
            else:
                self.send_response(404); self.end_headers()
        except Exception as e:
            self.send_json({"error": str(e)}, 500)


# ─── Start ────────────────────────────────────────────────────────────────────

def main():
    srv = HTTPServer(("localhost", PORT), Handler)
    print(f"""
╔══════════════════════════════════════════╗
║    nuLiga TVM Kalender-Manager           ║
╠══════════════════════════════════════════╣
║  http://localhost:{PORT}                   ║
║  Beenden: Strg+C                         ║
╚══════════════════════════════════════════╝
""")
    threading.Timer(0.8, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Gestoppt.")

if __name__ == "__main__":
    main()
