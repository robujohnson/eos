#!/usr/bin/env python3
"""Convert the EOS league stats spreadsheet into data.js.

Usage:
    python3 scripts/eos_stats_to_js.py path/to/EOS-stats.xlsx

The site (robujohnson.github.io/eos/) reads everything from the generated file, so
updating the stats is just: drop in the new spreadsheet, run this, commit.

Player roles are kept by hand in roles.js (player name -> role).
This script only adds players that are missing there (with an empty role);
roles already filled in are never overwritten.

Columns are looked up by header name in the page, so new or reordered columns
in the spreadsheet don't break anything.
"""

import json
import math
import os
import re
import sys
from datetime import datetime, timezone

import openpyxl

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
OUT = os.path.join(ROOT, 'data.js')
LOGO_DIR = os.path.join(ROOT, 'logos')
SITE_DATA = os.path.join(ROOT, 'js', 'data.js')  # optional (only exists in the cslans repo)


def clean(v):
    if isinstance(v, float):
        if v != v:  # NaN
            return None
        if v.is_integer():
            return int(v)
        return float(f'{v:.5g}')
    if isinstance(v, str):
        v = v.strip()
        return None if v in ('', 'nan') else v
    return v


def read_table(ws, header_rows=1, group_row=None):
    """Return (headers, rows) where rows stop at the first blank first cell."""
    all_rows = list(ws.iter_rows(values_only=True))
    if group_row is not None:
        groups, names = all_rows[group_row], all_rows[header_rows - 1]
        headers, g = [], None
        for gr, nm in zip(groups, names):
            g = gr or g
            headers.append(nm if g == 'Player' else f'{g}|{nm}')
    else:
        headers = [str(h).strip() if h is not None else '' for h in all_rows[header_rows - 1]]
    rows, trailing = [], []
    for r in all_rows[header_rows:]:
        if not r or r[0] is None or str(r[0]).strip() == '':
            trailing = [x for x in all_rows[header_rows + len(rows):] if x and x[0]]
            break
        rows.append([clean(x) for x in r[:len(headers)]])
    return headers, rows, trailing


def known_logos():
    """Map team name (lowercased) -> logo slug, from the main site's data."""
    mapping = {}
    try:
        with open(SITE_DATA, encoding='utf-8') as f:
            txt = f.read()
        for m in re.finditer(r"\{n:\s*([^,}]+?),\s*l:\s*([\w-]+)", txt):
            mapping.setdefault(m.group(1).strip().strip('"\'').lower(), m.group(2))
        for m in re.finditer(r"team:\s*'([^']+)',\s*logo:\s*'([\w-]+)'", txt):
            mapping.setdefault(m.group(1).lower(), m.group(2))
    except OSError:
        pass
    return mapping


def logo_for(team, mapping):
    candidates = [mapping.get(team.lower()), re.sub(r'[^a-z0-9]', '', team.lower()),
                  re.sub(r'[^a-z0-9]', '', team.lower().split('.')[0])]
    for c in candidates:
        if c and os.path.exists(os.path.join(LOGO_DIR, c + '.png')):
            return c
    return None


def update_roles(players):
    """Keep roles.js in sync: IGL list + optional manual role overrides.

    Roles are worked out automatically on the page (AWPer / Spacetaker /
    Pack rifler / Lurker / Rifler); a non-empty entry in EOS_ROLES overrides
    that. New players are added with "" and existing entries are never changed.
    """
    path = os.path.join(os.path.dirname(OUT), 'roles.js')
    roles, igls = {}, []
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            txt = f.read()
        m = re.search(r'window\.EOS_ROLES\s*=\s*(\{.*?\})\s*;', txt, re.S)
        if m:
            roles = json.loads(m.group(1))
        m = re.search(r'window\.EOS_IGLS\s*=\s*(\[.*?\])\s*;', txt, re.S)
        if m:
            igls = json.loads(m.group(1))
    added = [p for p in players if p not in roles]
    for p in added:
        roles[p] = ''
    with open(path, 'w', encoding='utf-8') as f:
        f.write('// In-game leaders. Shown as "IGL" next to the automatic role on the player card.\n')
        f.write('window.EOS_IGLS = ')
        json.dump(igls, f, ensure_ascii=False)
        f.write(';\n\n')
        f.write('// Roles are worked out automatically from the stats (AWPer, Spacetaker, Pack rifler,\n')
        f.write('// Lurker, Rifler). Put a role here only to override that for a player; "" = automatic.\n')
        f.write('window.EOS_ROLES = ')
        json.dump(roles, f, ensure_ascii=False, indent=2)
        f.write(';\n')
    return added


def man_advantage(wb, team_of):
    """Per team, from the kill log: what happens after the round's first kill.

    adv = rounds where the team got the opening kill (5v4); advNext = of those,
    rounds where the team also got the next kill (5v3).
    dis = rounds where the team lost the opening duel (4v5); disNext = of those,
    rounds where the team got the next kill back (4v4).
    Rounds with only one kill are left out.
    """
    if 'Kill values' not in wb.sheetnames:
        return {}
    rows = list(wb['Kill values'].iter_rows(values_only=True))
    h = [str(x) for x in rows[0]]
    ix = {k: h.index(k) for k in ('Match', 'Round', 'Time (s)', 'Killer', 'Victim')}
    rounds = {}
    for r in rows[1:]:
        if not r or r[ix['Match']] is None:
            continue
        rounds.setdefault((r[ix['Match']], r[ix['Round']]), []).append(r)
    out = {}
    for kills in rounds.values():
        kills.sort(key=lambda r: r[ix['Time (s)']] or 0)
        if len(kills) < 2:
            continue
        first, second = kills[0], kills[1]
        up, down = team_of.get(first[ix['Killer']]), team_of.get(first[ix['Victim']])
        nxt = team_of.get(second[ix['Killer']])
        if not up or not down or up == down or not nxt:
            continue
        a = out.setdefault(up, {'adv': 0, 'advNext': 0, 'dis': 0, 'disNext': 0})
        b = out.setdefault(down, {'adv': 0, 'advNext': 0, 'dis': 0, 'disNext': 0})
        a['adv'] += 1
        b['dis'] += 1
        if nxt == up:
            a['advNext'] += 1
        elif nxt == down:
            b['disNext'] += 1
    return out


def team_rounds(wb, team_of):
    """Per team, from the Rounds sheet (round winners and sides) and the kill log's opening kills:
    pistol rounds (1 and 13), CT / T round wins, all rounds, and real man-advantage conversion:
    adv / advWon = rounds where the team got the opening kill (5v4) / won them;
    dis / disWon = rounds where the team lost the opening duel (4v5) / still won them."""
    if 'Rounds' not in wb.sheetnames:
        return {}
    rows = list(wb['Rounds'].iter_rows(values_only=True))
    h = [str(x) for x in rows[0]]
    R = [dict(zip(h, r)) for r in rows[1:] if r and r[0]]
    opening = {}
    if 'Kill values' in wb.sheetnames:
        kv = list(wb['Kill values'].iter_rows(values_only=True))
        kh = [str(x) for x in kv[0]]
        for r in kv[1:]:
            k = dict(zip(kh, r))
            if k.get('Match') and k.get('Opening') in (True, 1, 'TRUE', 'True'):
                opening[(k['Match'], k['Round'])] = team_of.get(k.get('Killer'))
    out = {}

    def t(name):
        return out.setdefault(name, dict(rounds=0, won=0, pistol=0, pistolWon=0, ct=0, ctWon=0, tr=0, tWon=0,
                                          adv=0, advWon=0, dis=0, disWon=0))
    for r in R:
        ct, tt, win, rn = r.get('CT team'), r.get('T team'), r.get('Winner'), r.get('Round')
        if not ct or not tt or not win:
            continue
        for team, side in ((ct, 'ct'), (tt, 'tr')):
            x = t(team)
            w = int(win == team)
            x['rounds'] += 1; x['won'] += w
            x[side] += 1; x['ctWon' if side == 'ct' else 'tWon'] += w
            if rn in (1, 13):
                x['pistol'] += 1; x['pistolWon'] += w
        first = opening.get((r.get('Match'), rn))
        if first in (ct, tt):
            other = tt if first == ct else ct
            t(first)['adv'] += 1; t(first)['advWon'] += int(win == first)
            t(other)['dis'] += 1; t(other)['disWon'] += int(win == other)
    return out


# Columns the website actually reads (keeps data.js small). If app.js starts using another
# Advanced or Per map column, add it here.
ADV_KEEP = ['Player', 'Team',
            'Aim|Accuracy (enemy spotted)', 'Aim|Counter-strafing', 'Aim|Crosshair placement (\u00b0)',
            'Aim|Head accuracy', 'Aim|Spray accuracy',
            'Closing|Clutch Swing', 'Closing|Clutch wins', 'Closing|Clutches',
            'Firepower|Duel win%', 'Firepower|Duel win% over expected',
            'Multi-kills|2K', 'Multi-kills|3K', 'Multi-kills|4K', 'Multi-kills|5K',
            'Opening|Attempts', 'Opening|Opening Swing', 'Opening|Wins',
            'Positioning|Flank kills',
            'Sniping|AWP kills%',
            'Trading|Trade kill success%', 'Trading|Trade kills', 'Trading|Trade opportunities',
            'Trading|Tradeable death%', 'Trading|Traded death success%',
            'Utility (per round)|Flash assists', 'Utility (per round)|Utility dmg']
PERMAP_KEEP = ['Match', 'Player', 'Team', 'Rounds', 'K', 'D', 'ADR', 'KAST', 'EOS Rating', 'Round Swing / rd', 'Duel Swing / map']


def keep_cols(h, rows, keep):
    idx = [h.index(c) for c in keep if c in h]
    return {'h': [h[i] for i in idx], 'rows': [[r[i] for i in idx] for r in rows]}


def soften_map(r):
    """Single-map EOS Rating with a soft floor.

    One map is a small sample, and the season-scaled formula is linear, so a really bad map can go
    to 0.2 or even below zero. Below 1.00 the rating becomes e^(r - 1): unchanged near 1.00
    (0.90 -> 0.90, 0.70 -> 0.74), softer further down (0.40 -> 0.55, 0.20 -> 0.45) and never
    negative (-0.20 -> 0.30). Ratings of 1.00 and above are left as they are.
    """
    return r if r >= 1 else math.exp(r - 1)


def soften_map_ratings(h, rows):
    if 'EOS Rating' not in h:
        return
    i = h.index('EOS Rating')
    for row in rows:
        if isinstance(row[i], (int, float)):
            row[i] = round(soften_map(row[i]), 4)


def norm_name(n):
    # Case-insensitive, and 0 == o (m0n0xx -> Monoxx.webp)
    return re.sub(r'[^a-z0-9]', '', str(n).lower()).replace('0', 'o')


def player_photos(players, team_logos):
    """Map player name -> photo file in logos/ (e.g. logos/myltsi.webp)."""
    files = {}
    for f in sorted(os.listdir(LOGO_DIR)):
        stem, ext = os.path.splitext(f)
        if ext.lower() not in ('.webp', '.png', '.jpg', '.jpeg') or stem in team_logos:
            continue
        files.setdefault(norm_name(stem), f)
    return {p: files[norm_name(p)] for p in players if norm_name(p) in files}


DATED = re.compile(r'\d{4}-\d{2}-\d{2}_\d{2}-\d{2}')
RESULT = re.compile(r'^(.+?)\s+(\d+)\s*[–—-]\s*(.+?)\s+(\d+)$')


def load_playoff_schedule():
    """Playoff entries from schedule.js (one JSON object per line)."""
    path = os.path.join(os.path.dirname(OUT), 'schedule.js')
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding='utf-8'):
        m = re.search(r'\{.*\}', line)
        if m and '"Playoffs"' in line:
            out.append(json.loads(m.group(0)))
    return out


def date_undated_demos(wb):
    """Give demos named without the match id and date (e.g. 'HAVU-BOJONG-de_nuke') the date of their playoff
    match from schedule.js, so the site groups them into one series and counts them as playoffs.

     If the two teams meet once in the playoffs, all their undated maps go to that match. If they meet more
    than once, the maps are taken in sheet order and cut into series (first to 2 map wins), and the n-th
    series goes to the n-th playoff entry for that pair - the sheet is sorted by name, so check the result. The new name keeps the original and adds a
    stable id plus the scheduled date and time, in the same pattern as real demo names.
    """
    import hashlib
    ws = wb['Matches']
    rows = list(ws.iter_rows(min_row=2))
    head = [c.value for c in next(ws.iter_rows(max_row=1))]
    di, ri = head.index('Demo file'), head.index('Result')
    by_pair, dated, latest = {}, set(), ''
    for r in rows:
        name, res = r[di].value, r[ri].value
        m = RESULT.match(str(res or ''))
        if not name or not m:
            continue
        d = re.search(r'(\d{4}-\d{2}-\d{2})_\d{2}-\d{2}', str(name))
        if d:   # a properly named demo: that pair has a match on that date
            dated.add((tuple(sorted((m.group(1), m.group(3)))), d.group(1)))
            latest = max(latest, d.group(1))
            continue
        by_pair.setdefault(tuple(sorted((m.group(1), m.group(3)))), []).append((str(name), m.group(1), int(m.group(2)), m.group(3), int(m.group(4))))
    if not by_pair:
        return {}
    sched = load_playoff_schedule()
    rename = {}
    for pair, maps in by_pair.items():
        # candidate matches: this pair, already played by the newest demo in the sheet, and not already
        # covered by properly named demos of the same pair on that date
        entries = sorted([e for e in sched if e.get('a') and e.get('b') and tuple(sorted((e['a'], e['b']))) == pair
                          and (not latest or e['date'] <= latest) and (pair, e['date']) not in dated],
                         key=lambda e: (e['date'], e.get('time', '')))
        if len(entries) <= 1:
            series = [maps]   # one playoff meeting: all their undated maps belong to it
        else:
            print(f'WARNING: {pair[0]} and {pair[1]} meet {len(entries)} times in the playoffs; undated maps are split '
                  'in sheet order - check the series on the site')
            series = None
        cur, wins = [], {}
        split = series is None
        if split:
            series = []
        for mp in (maps if split else []):
            cur.append(mp)
            w = mp[1] if mp[2] > mp[4] else mp[3]
            wins[w] = wins.get(w, 0) + 1
            if max(wins.values()) >= 2:
                series.append(cur); cur, wins = [], {}
        if cur:
            series.append(cur)
        for i, ser in enumerate(series):
            if i >= len(entries):
                print(f'WARNING: no playoff match in schedule.js for {pair[0]} vs {pair[1]} (series {i + 1}); '
                      f'these maps count as regular season: ' + ', '.join(m[0] for m in ser))
                continue
            e = entries[i]
            if len(ser) > (e.get('bo') or 3):
                print(f'WARNING: {len(ser)} undated maps matched to {e["label"]} (BO{e.get("bo") or 3}) - check the series on the site')
            h = hashlib.md5((e['label'] + e['date']).encode()).hexdigest()
            uid = f'{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}'
            hh, mm = (int(x) for x in e.get('time', '00:00').split(':'))
            for k, mp in enumerate(ser):
                t = hh * 60 + mm + 50 * k
                rename[mp[0]] = f'{mp[0]}-{uid}-{e["date"]}_{t // 60:02d}-{t % 60:02d}-00'
            print(f'Undated demos matched to {e["label"]} ({e["date"]}): ' + ', '.join(m[0] for m in ser))
    for sh in wb.worksheets:
        for row in sh.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value in rename:
                    c.value = rename[c.value]
    return rename


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    wb = openpyxl.load_workbook(sys.argv[1], data_only=True)
    date_undated_demos(wb)

    lb_h, lb_rows, lb_tail = read_table(wb['Leaderboard'])
    adv_h, adv_rows, _ = read_table(wb['Advanced'], header_rows=2, group_row=0)
    pm_h, pm_rows, _ = read_table(wb['Per map'])
    soften_map_ratings(pm_h, pm_rows)
    m_h, m_rows, _ = read_table(wb['Matches'])
    pos_h, pos_rows, _ = read_table(wb['Positions']) if 'Positions' in wb.sheetnames else ([], [], [])
    # Weapons sheet (per player per weapon duels); only the columns the site uses, to keep data.js small
    wpn = {'h': [], 'rows': []}
    if 'Weapons' in wb.sheetnames:
        w_h, w_rows, _ = read_table(wb['Weapons'])
        keep = [c for c in ('Player', 'Team', 'Weapon', 'Class', 'Duels', 'Won', 'Expected win%', 'Kills', 'HS%') if c in w_h]
        idx = [w_h.index(c) for c in keep]
        wpn = {'h': keep, 'rows': [[r[i] for i in idx] for r in w_rows]}

    glossary = []
    if 'Glossary' in wb.sheetnames:
        for r in list(wb['Glossary'].iter_rows(values_only=True))[1:]:
            if r[0] and r[1] and r[0] not in ('How to update',):
                glossary.append([str(r[0]).strip(), str(r[1]).strip()])
    glossary.append(['Single-map rating', 'EOS Rating for one map (scoreboards). One map is a small sample, so ratings '
                     'below 1.00 get a soft floor, e^(rating - 1): 0.90 stays 0.90, a 0.40 map shows 0.55 and no map '
                     'goes below zero. Series ratings are averages of these, weighted by rounds. Season ratings are unchanged.'])

    note = next((str(r[0]) for r in lb_tail if r[0] and str(r[0]).startswith('Updated')), '')
    updated = re.search(r'Updated ([\d-]+ [\d:]+)', note)

    teams = sorted({r[lb_h.index('Team')] for r in lb_rows if r[lb_h.index('Team')]}, key=str.lower)
    mapping = known_logos()
    logos = {t: logo_for(t, mapping) for t in teams}

    player_names = [r[lb_h.index('Player')] for r in lb_rows]
    photos = player_photos(player_names, {l for l in logos.values() if l})

    data = {
        'updated': updated.group(1) if updated else datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M'),
        'note': note,
        'minRounds': int(m.group(1)) if (m := re.search(r'under (\d+) rounds', note)) else 60,
        'logos': logos,
        'photos': photos,
        'manAdv': man_advantage(wb, {r[lb_h.index('Player')]: r[lb_h.index('Team')] for r in lb_rows}),
        'teamRounds': team_rounds(wb, {r[lb_h.index('Player')]: r[lb_h.index('Team')] for r in lb_rows}),
        'leaderboard': {'h': lb_h, 'rows': lb_rows},
        'advanced': keep_cols(adv_h, adv_rows, ADV_KEEP),
        'perMap': keep_cols(pm_h, pm_rows, PERMAP_KEEP),
        'matches': {'h': m_h, 'rows': m_rows},
        'weapons': wpn,
        'glossary': glossary,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('// Generated by scripts/eos_stats_to_js.py — do not edit by hand.\n')
        f.write('window.EOS_DATA = ')
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        f.write(';\n')
    added = update_roles([r[lb_h.index('Player')] for r in lb_rows])

    # Bump cache-busting version on the page's script tags.
    page = os.path.join(os.path.dirname(OUT), 'index.html')
    if os.path.exists(page):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        with open(page, encoding='utf-8') as f:
            html = f.read()
        html = re.sub(r'((?:data|app|roles|schedule|extra-results|history|season-menu)\.js\?v=)\d+', r'\g<1>' + stamp, html)
        with open(page, 'w', encoding='utf-8') as f:
            f.write(html)
    fpage = os.path.join(os.path.dirname(OUT), 'faceit', 'index.html')
    if os.path.exists(fpage):
        with open(fpage, encoding='utf-8') as f:
            html = f.read()
        html = re.sub(r'(/eos/(?:data|history|season-menu)\.js\?v=)\d+', r'\g<1>' + stamp, html)
        with open(fpage, 'w', encoding='utf-8') as f:
            f.write(html)
    spage = os.path.join(os.path.dirname(OUT), 'seasons', 'index.html')
    if os.path.exists(spage):
        with open(spage, encoding='utf-8') as f:
            html = f.read()
        html = re.sub(r'(/eos/(?:data|history|season-menu)\.js\?v=)\d+', r'\g<1>' + stamp, html)
        with open(spage, 'w', encoding='utf-8') as f:
            f.write(html)
    print(f'Wrote {OUT}: {len(lb_rows)} players, {len(m_rows)} maps, {len(teams)} teams')
    if added:
        print(f'Added {len(added)} new player(s) to roles.js:', ', '.join(added))
    print(f'Photos: {len(photos)}/{len(player_names)} players;', 'missing:', ', '.join(p for p in player_names if p not in photos) or 'none')
    print('Logos:', ', '.join(f'{t}={l or "placeholder"}' for t, l in logos.items()))


if __name__ == '__main__':
    main()
