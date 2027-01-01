#!/usr/bin/env python3
"""Build the Etsy Pulse static site from the data in this repo.

Usage: python scripts/build_site.py [--out _site]

Inputs (all committed in the repo, nothing fetched at build time):
  data/panel/<cut>/{movers,categories,rising}.csv + meta.json   (scripts/export_panel_cut.py)
  data/niche/<cut>/{summary,listings}.csv + meta.json            (scripts/niche_snapshot.py)
Reports: Overview, Top Movers, Hot Categories, Rising Shops, Niche Prices, and
Breakouts (only when an older panel cut exists to compare with).
Every number on the page is read from those files; the "what this means" bullets
are templated from the same rows. Nothing is invented.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import html
import json
import os
import shutil
import sys
import re
import statistics
from zoneinfo import ZoneInfo

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
# DOMAIN-1: the site's base URL is ONE value, config/site.json "base_url" (canonical/og:url/sitemap/robots/JSON-LD all derive
# from SITE_URL). Flip it to "https://www.etsypulse.ca/" only after DNS for www.etsypulse.ca resolves to GitHub Pages and the
# Pages custom domain is set (scripts: /workspace/domain-1/apply.sh). GITHUB_IO_URL stays as the legacy address.
GITHUB_IO_URL = "https://geminigeorge22.github.io/publicrecords-data/"
SITE_URL = json.load(open(os.path.join(ROOT, "config", "site.json"), encoding="utf-8"))["base_url"]
assert SITE_URL.startswith("https://") and SITE_URL.endswith("/"), "config/site.json base_url must be https://... ending in /"
CTA_URL = "https://publicrecords-redirect.publicrecords.workers.dev/r/site-cta"
TRACKER_URL = "https://publicrecords-redirect.publicrecords.workers.dev/r/site-tracker"
R = "https://publicrecords-redirect.publicrecords.workers.dev/r/"
# FIRST-USERS-ETSY (t840u/t837u): every page used to link to Velocity via the logged /r/ hand-off
# (BEACON-1: no direct apify.com Store hrefs). HOLD-VELOCITY (2026-11-27, Mark t1428u): etsy-shop-velocity
# is unhealthy (66.1% fail), so /r/site-store-tracker now 302s to etsy-search-scraper in Console (same
# convention as "Or open it on Apify" / site-run). Keep the slug so already-published HTML keeps working.
# CLICKS-1 site UTM rides on the request; worker withUtm merges utm_* onto the target.
# Read-back counts utm_content=track-shop. Button copy no longer promises sales tracking.
TRACK_SHOP_SLUG = "site-store-tracker"
TRACK_SHOP_UTM = "utm_source=site&utm_medium=web&utm_campaign=etsypulse&utm_content=track-shop"
TRACK_SHOP_LABEL = {
    "en": "Open this shop on Apify",
    "fr": "Ouvrir cette boutique sur Apify",
    "tr": "Bu mağazayı Apify'de aç",
}


def track_shop_href(shop=None, lang="en"):
    from urllib.parse import quote
    parts = []
    if lang and lang != "en":
        parts.append(f"t={lang}")  # check_loc: Store /r/site-* links need ?t=<lang>
    parts.append(TRACK_SHOP_UTM)
    if shop:
        parts.append("utm_term=" + quote(str(shop)[:80], safe=""))
    return f"{R}{TRACK_SHOP_SLUG}?{'&'.join(parts)}"


def track_shop_a(lang="en", T=None, shop=None):
    # MEMO-1g row 2: en pages may be built with another locale's T (dm_page loads tr strings for en); the label follows
    # lang only, so an en page never shows a foreign track label.
    label = ((T or {}).get("track_shop") if lang != "en" else None) or TRACK_SHOP_LABEL.get(lang) or TRACK_SHOP_LABEL["en"]
    return f'<a class="track" href="{E(track_shop_href(shop, lang))}" rel="noopener">{E(label)}</a>'


def track_shop_footer_p(lang="en", T=None):
    return f"<p>{track_shop_a(lang, T)}</p>"

# BEACON-1 (Mark 2026-10-08): every page sends ONE anonymous page-view beacon to the worker: page name, referrer host only,
# utm_content/from tag, ?me=1 (own) and ?test=1 (not logged) passed through. No cookies (credentials:'omit'), no storage, no IDs.
VIEW_BEACON = "https://publicrecords-redirect.publicrecords.workers.dev/e/view"
def view_js(name):
    pg = re.sub(r"\.html$", "", name).replace("index", "home")
    return ("<script>(function(){try{if(window.__epr)return;var q=new URLSearchParams(location.search),r='';try{r=document.referrer?new URL(document.referrer).hostname:''}catch(e){}"
            f"var u='{VIEW_BEACON}?p={pg}'+(r?'&r='+encodeURIComponent(r):'')+'&from='+encodeURIComponent((q.get('utm_content')||q.get('from')||'').slice(0,40))"
            "+(q.get('me')==='1'?'&me=1':'')+(q.get('test')==='1'?'&test=1':'');"
            "fetch(u,{method:'POST',mode:'no-cors',credentials:'omit',keepalive:true,referrerPolicy:'no-referrer'})}catch(e){}})();</script>")
X_URL = "https://x.com/EtsyPulse"
ORANGE = "#FD5E02"
PUBLIC_N = 10   # t518u: free reports show the top 10 only; the top 50 is the visitor's own custom report
CUSTOM_N = 50
E = html.escape


# ---------------------------------------------------------------- data
def read_csv(p):
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def cuts(kind):
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "data", kind, "20*"))
                  if os.path.isdir(p))


def load_panel(cut):
    d = os.path.join(ROOT, "data", "panel", cut)
    out = {"cut": cut, "meta": json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))}
    for k in ("movers", "categories", "rising"):
        rows = read_csv(os.path.join(d, f"{k}.csv"))
        for r in rows:
            for f in ("rank", "sales_7d_delta", "sales_total", "days_observed", "shops_moving",
                      "total_7d_delta", "median_7d_delta", "shops_in_top50", "top_shop_7d_delta"):
                if r.get(f) not in (None, ""):
                    r[f] = int(float(r[f]))
            if r.get("gain_pct_of_lifetime") not in (None, ""):
                r["gain_pct_of_lifetime"] = float(r["gain_pct_of_lifetime"])
        out[k] = rows[:PUBLIC_N]
    return out


def load_niche(cut):
    d = os.path.join(ROOT, "data", "niche", cut)
    if not os.path.exists(os.path.join(d, "summary.csv")):
        return None
    rows = read_csv(os.path.join(d, "summary.csv"))
    for r in rows:
        for k, v in list(r.items()):
            if k in ("keyword", "from_category"):
                continue
            try:
                r[k] = float(v) if v not in ("", None) else None
            except ValueError:
                pass
    return {"cut": cut, "meta": json.load(open(os.path.join(d, "meta.json"), encoding="utf-8")), "rows": rows}


# ---------------------------------------------------------------- helpers
def leaf(cat):
    s = cat.split(" > ")[-1]
    return s[:1].upper() + s[1:]


def dept(cat):
    s = cat.split(" > ")[0]
    return s[:1].upper() + s[1:]


def n(x):
    return f"{int(x):,}"


def plus(x):
    return f"+{int(x):,}"


def money(x):
    return "—" if x is None else (f"${x:,.0f}" if x >= 10 else f"${x:,.2f}")


def pct(x, d=0):
    return f"{x * 100:.{d}f}%"


# SITE-1 (t566u): the AI page's sample conversation + free CSV come from ONE existing Etsy Search run on build >= 0.2.8,
# fetched read-only by scripts/ai_sample.py into data/ai-sample/. Numbers on the page are computed from these rows.
AI_SAMPLE_DIR = os.path.join(ROOT, "data", "ai-sample")
AI_SAMPLE_MAX = 20   # default maxItems of the buyer path (whole run); the sample CSV is that one run, all of its rows


def load_ai_sample():
    mp = os.path.join(AI_SAMPLE_DIR, "meta.json")
    if not os.path.exists(mp):
        return None
    meta = json.load(open(mp, encoding="utf-8"))
    rows = read_csv(os.path.join(AI_SAMPLE_DIR, "listings.csv"))
    b = tuple(int(x) for x in str(meta.get("build_number") or "0.0.0").split("."))
    if meta.get("status") != "SUCCEEDED" or b < (0, 2, 8) or len(rows) != meta.get("dataset_item_count"):
        raise SystemExit(f"ai-sample: run {meta.get('run_id')} not usable (status/build/row count)")
    for r in rows:
        r["price"] = float(r["price"])
        r["position"] = int(r["position"])
        for k in ("bestseller", "star_seller", "is_ad", "free_shipping"):
            r[k] = r.get(k) == "True"
    rows.sort(key=lambda r: r["position"])
    return {"meta": meta, "rows": rows}


def money(v):
    return f"${v:,.2f}"


def nice_date(iso):
    d = dt.date.fromisoformat(iso)
    return d.strftime("%b %-d, %Y")


def share_word(k, total):
    return f"{k} of the top {total}"


# ---------------------------------------------------------------- insights
def movers_insights(P):
    m, meta = P["movers"], P["meta"]
    out = []
    top10 = m[:10]
    by = {}
    for r in top10:
        if r["category"] != "unknown":   # shops with no category yet are not a category
            by.setdefault(r["category"], []).append(r)
    cat, rows = max(by.items(), key=lambda kv: (len(kv[1]), sum(x["sales_7d_delta"] for x in kv[1]))) if by else (None, [])
    if len(rows) >= 2:
        out.append(f"<b>{E(leaf(cat))}</b> hold {len(rows)} of the top 10, "
                   f"<b>{plus(sum(x['sales_7d_delta'] for x in rows))}</b> sales combined in 7 days.")
    a, b = m[0], m[1]
    out.append(f"#1 <b>{E(a['shop_name'])}</b> added <b>{plus(a['sales_7d_delta'])}</b> sales, "
               f"{a['sales_7d_delta'] / b['sales_7d_delta']:.1f}× the #2 shop ({E(b['shop_name'])}, {plus(b['sales_7d_delta'])}).")
    small = max(m[:PUBLIC_N], key=lambda r: r["gain_pct_of_lifetime"])
    out.append(f"Size isn't the whole story: <b>{E(small['shop_name'])}</b> has {n(small['sales_total'])} lifetime sales "
               f"and added {plus(small['sales_7d_delta'])} this week, <b>{small['gain_pct_of_lifetime']:.1f}%</b> of everything "
               f"it has ever sold.")
    t10 = sum(r["sales_7d_delta"] for r in top10)
    tot = meta["total_7d_delta_ge_min"]
    share = t10 / tot
    out.append(f"The top 10 shops took <b>{pct(share)}</b> of all 7-day gains we measured "
               f"({plus(t10)} of {plus(tot)}). "
               + ("Momentum is concentrated." if share >= 0.25 else "Gains are spread across many shops, not just the top 10."))
    d = {}
    for r in m:
        d[dept(r["category"])] = d.get(dept(r["category"]), 0) + 1
    d.pop("Unknown", None)
    if d:
        k, v = max(d.items(), key=lambda kv: kv[1])
        if v >= 2:
            out.append(f"<b>{E(k)}</b> is the busiest department: {v} of the top {len(m)} movers.")
    return out


def category_insights(P):
    c, meta = P["categories"], P["meta"]
    out = []
    a = c[0]
    out.append(f"<b>{E(leaf(a['category']))}</b> lead: {a['shops_moving']} shops gaining, <b>{plus(a['total_7d_delta'])}</b> "
               f"combined. The leader, {E(a['top_shop'])}, is {pct(a['top_shop_7d_delta'] / a['total_7d_delta'])} of that.")
    broad = max(c, key=lambda r: (r["shops_moving"], r["total_7d_delta"]))
    if broad is not a:
        out.append(f"Broadest demand: <b>{E(leaf(broad['category']))}</b> have the most shops gaining "
                   f"({broad['shops_moving']}), so it's not one shop carrying it. A typical shop there added about {plus(broad['median_7d_delta'])} sales this week.")
    big = [r for r in c if r["shops_moving"] >= 10]
    if big:
        med = max(big, key=lambda r: r["median_7d_delta"])
        out.append(f"Best typical shop: in <b>{E(leaf(med['category']))}</b> a typical growing shop added about "
                   f"<b>{plus(med['median_7d_delta'])}</b> sales this week (categories with 10+ growing shops).")
    t3 = sum(r["total_7d_delta"] for r in c[:3])
    # share of the gains of shops WITH a category (shops with no category yet are not in any category's total)
    tot = meta.get("total_7d_delta_ge_min_known_category") or meta["total_7d_delta_ge_min"]
    out.append(f"The top 3 categories account for <b>{pct(t3 / tot)}</b> of the 7-day gains of shops with a known category "
               f"({n(meta['categories'])} categories had shops gaining).")
    conc = [r for r in c if r["shops_moving"] >= 5]
    if conc:
        top = max(conc, key=lambda r: r["top_shop_7d_delta"] / r["total_7d_delta"])
        out.append(f"Most top-heavy: <b>{E(leaf(top['category']))}</b>. {E(top['top_shop'])} alone is "
                   f"{pct(top['top_shop_7d_delta'] / top['total_7d_delta'])} of the category's gain. One shop drives most of it.")
    return out


def rising_insights(P):
    r = P["rising"]
    if not r:
        return []
    out = []
    a = r[0]
    out.append(f"<b>{E(a['shop_name'])}</b> ({n(a['sales_total'])} lifetime sales) added <b>{plus(a['sales_7d_delta'])}</b> "
               f"in a week, {a['gain_pct_of_lifetime']:.1f}% of its lifetime total.")
    cnt = {}
    for x in r:
        if x["category"] != "unknown":
            cnt[x["category"]] = cnt.get(x["category"], 0) + 1
    if cnt:
        k, v = max(cnt.items(), key=lambda kv: kv[1])
        if v >= 2:
            out.append(f"<b>{E(leaf(k))}</b> show up {v} times in this list of {len(r)}: the most of any category here.")
    med = statistics.median(x["sales_7d_delta"] for x in r)
    out.append(f"A typical shop in this list added about <b>{plus(med)}</b> sales this week, about {med / 7:.0f} a day.")
    top10 = sum(x["sales_7d_delta"] for x in r[:10])
    out.append(f"The top 10 small shops added {plus(top10)} sales between them in 7 days.")
    return out


def niche_insights(N):
    rows = [r for r in N["rows"] if (r.get("listings") or 0) >= 20]
    out = []
    if not rows:
        return out
    for r in rows[:3]:
        bands = {k[5:]: v for k, v in r.items() if k.startswith("band ")}
        bk, bv = max(bands.items(), key=lambda kv: kv[1] or 0)
        out.append(f"<b>“{E(r['keyword'])}”</b>: typical price {money(r['price_median'])}; most charge "
                   f"{money(r['price_p25'])}–{money(r['price_p75'])}. Most crowded price range: {E(bk)} "
                   f"({int(bv)} of the top {int(r['listings'])} results).")
    hi = max(rows, key=lambda r: r["bestseller_share"])
    lo = min(rows, key=lambda r: r["bestseller_share"])
    if hi is not lo:
        out.append(f"Bestseller badges: <b>{pct(hi['bestseller_share'])}</b> of the top <b>{E(hi['keyword'])}</b> results have one "
                   f"vs {pct(lo['bestseller_share'])} for {E(lo['keyword'])}. Fewer badges can mean the top spots are easier to win.")
    fs = max(rows, key=lambda r: r["free_shipping_share"])
    out.append(f"Free shipping is most common in <b>{E(fs['keyword'])}</b>: {pct(fs['free_shipping_share'])} of the top results offer it.")
    return out


def breakout_rows(cur, prev):
    pr = {r["shop_name"].lower(): r["rank"] for r in prev["movers"]}
    new, jumps = [], []
    for r in cur["movers"]:
        b = pr.get(r["shop_name"].lower())
        if b is None:
            new.append(r)
        elif b - r["rank"] > 0:
            jumps.append({**r, "was": b, "jump": b - r["rank"]})
    jumps.sort(key=lambda r: -r["jump"])
    return new, jumps


# ---------------------------------------------------------------- html pieces
CSS = """
:root{--o:#FD5E02;--o2:#ff8a3d;--bg:#fafaf9;--card:#fff;--ink:#17171a;--mut:#62626b;--line:#ececee;--chip:#f4f4f5;--link:#c2410c;--bar:#ffe3d1}
@media (prefers-color-scheme:dark){:root{--bg:#0e0e10;--card:#17171b;--ink:#f4f4f5;--mut:#a1a1aa;--line:#26262b;--chip:#222227;--link:#ff9a5c;--bar:#3a2416}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Inter,sans-serif}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:1080px;margin:0 auto;padding:0 16px}
.top{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:saturate(1.4) blur(10px);border-bottom:1px solid var(--line)}
.top .wrap{display:flex;align-items:center;gap:12px;height:56px}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;color:var(--ink);letter-spacing:-.01em;font-size:17px;white-space:nowrap}
.brand img{width:30px;height:30px;border-radius:8px}
.brand:hover{text-decoration:none}
.top .x{margin-left:auto;font-size:14px;font-weight:600;white-space:nowrap}
.lsel{position:relative;flex:0 0 auto}
.lsel summary{list-style:none;display:flex;align-items:center;gap:6px;cursor:pointer;font-size:14px;font-weight:700;color:var(--ink);background:var(--chip);border:1px solid var(--line);border-radius:999px;padding:5px 11px;white-space:nowrap;user-select:none}
.lsel summary::-webkit-details-marker{display:none}.lsel summary::marker{content:""}
.lsel summary svg{width:16px;height:16px;flex:0 0 auto}.lsel summary .cv{font-size:10px;opacity:.7}
.lsel[open] summary{border-color:var(--o)}
.lsel ul{position:absolute;right:0;top:calc(100% + 6px);margin:0;padding:6px;list-style:none;min-width:160px;background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 32px rgba(0,0,0,.16);z-index:20}
.lsel li a{display:flex;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;color:var(--ink);font-weight:600;font-size:15px}
.lsel li a:hover{background:var(--chip);text-decoration:none}.lsel li a[aria-current]{color:var(--o)}.lsel li a[aria-current]::after{content:"✓"}
.lsel .lc{display:none}@media(max-width:560px){.lsel .ln{display:none}.lsel .lc{display:inline}}
@media(max-width:420px){.top .x .fw{display:none}}
.howtr{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.howtr ol{margin:8px 0 10px;padding-left:20px}.howtr li{margin:0 0 8px}.howtr li p{margin:2px 0 0;color:var(--mut);font-size:14.5px}
.howtr .note{font-size:14px;color:var(--mut)}
.rlinks{display:flex;flex-wrap:wrap;gap:8px}.rlinks a{background:var(--chip);color:var(--ink);border-radius:999px;padding:6px 12px;font-weight:600;font-size:14px}
nav.tabs{border-bottom:1px solid var(--line);background:var(--bg)}
nav.tabs .wrap{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;padding-top:8px;padding-bottom:8px}
nav.tabs .wrap::-webkit-scrollbar{display:none}
nav.tabs a{flex:0 0 auto;padding:7px 13px;border-radius:999px;background:var(--chip);color:var(--ink);font-size:14px;font-weight:600}
nav.tabs a.on{background:var(--o);color:#fff}
nav.tabs a:hover{text-decoration:none}
.hero{position:relative;overflow:hidden;background:linear-gradient(120deg,#FD5E02 0%,#ff7a1f 55%,#e64a00 100%);color:#fff}
.hero svg.pulse{position:absolute;left:0;right:0;bottom:8px;width:100%;height:90px;opacity:.35}
.hero .wrap{position:relative;padding-top:34px;padding-bottom:40px}
.eyebrow{font-size:13px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;opacity:.9}
.hero h1{font-size:clamp(28px,6.4vw,46px);line-height:1.08;margin:8px 0 10px;letter-spacing:-.025em;font-weight:850}
.hero p.lede{font-size:clamp(16px,2.6vw,19px);margin:0;max-width:680px;opacity:.95}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}
.chips b{font-weight:800}
.hero .cov{margin:12px 0 0;font-size:13.5px;line-height:1.5;opacity:.95;max-width:760px}
.chips span{background:rgba(255,255,255,.18);border:1px solid rgba(255,255,255,.28);border-radius:999px;padding:4px 11px;font-size:13px;font-weight:600}
.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:14px;position:relative}
@media(min-width:760px){.kpis{grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 14px 12px;box-shadow:0 6px 24px rgba(0,0,0,.06)}
.kpi .v{overflow-wrap:anywhere;font-size:clamp(22px,5.4vw,30px);font-weight:850;letter-spacing:-.02em;line-height:1.1;color:var(--o)}
.kpi .l{font-size:13px;color:var(--mut);margin-top:4px;line-height:1.3}
section{margin:28px 0}
h2{font-size:clamp(21px,4.4vw,27px);letter-spacing:-.02em;margin:0 0 6px;font-weight:800}
.sub{color:var(--mut);margin:0 0 14px;font-size:15px}
.insights{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--o);border-radius:14px;padding:14px 16px 6px}
.insights h3{margin:0 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--o)}
.insights ul{margin:0;padding-left:18px}.insights li{margin:0 0 9px}
.grid{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media(min-width:760px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
.rcard{display:block;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;color:var(--ink);transition:transform .12s,border-color .12s}
.rcard:hover{text-decoration:none;border-color:var(--o);transform:translateY(-2px)}
.rcard .t{font-weight:800;font-size:18px;display:flex;justify-content:space-between;gap:8px}
.rcard .t span{color:var(--o)}
.rcard .d{color:var(--mut);font-size:14px;margin:2px 0 10px}
.mini{list-style:none;margin:0;padding:0}
.mini li{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-top:1px solid var(--line);font-size:15px}
.mini li b{font-variant-numeric:tabular-nums;color:var(--o);white-space:nowrap}
.mini li .nm{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* table-cards: cards on mobile, aligned rows on desktop */
.tc{display:grid;gap:10px}
.tc .hd{display:none}
.row{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px;display:grid;grid-template-columns:34px 1fr auto;grid-template-areas:"rk nm big" "rk meta meta" "rk bar bar";column-gap:10px;row-gap:4px;align-items:center}
.row .rk{grid-area:rk;align-self:start;font-weight:800;color:var(--mut);font-variant-numeric:tabular-nums;font-size:15px;padding-top:2px}
.row .nm{grid-area:nm;font-weight:700;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:16px}
.row .big{grid-area:big;font-weight:850;font-size:20px;color:var(--o);font-variant-numeric:tabular-nums;white-space:nowrap;letter-spacing:-.01em}
.row .meta{grid-area:meta;display:flex;flex-wrap:wrap;gap:6px 12px;font-size:13px;color:var(--mut)}
.row .meta .c{background:var(--chip);color:var(--ink);border-radius:999px;padding:1px 9px;font-weight:600}
.row .meta em{font-style:normal}
.row .meta b{color:var(--ink);font-weight:700;font-variant-numeric:tabular-nums}
.row .bar{grid-area:bar;height:6px;border-radius:6px;background:var(--line);overflow:hidden;margin-top:4px}
.row .bar i{display:block;height:100%;background:linear-gradient(90deg,var(--o),var(--o2));border-radius:6px}
.row.top3{border-color:color-mix(in srgb,var(--o) 45%,var(--line))}
.row.top3 .rk{color:var(--o)}
@media(min-width:900px){
 .tc{gap:0;border:1px solid var(--line);border-radius:16px;overflow:hidden;background:var(--card)}
 .tc .hd,.tc .row{display:grid;grid-template-columns:var(--cols);grid-template-areas:none;align-items:center;column-gap:14px;padding:10px 16px;border:0;border-radius:0}
 .tc .hd{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);font-weight:700;background:var(--chip)}
 .tc .row{border-top:1px solid var(--line)}
 .tc .row>*{grid-area:auto}
 .row .meta{display:contents}
 .row .meta>span{font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
 .row .meta>span:not(.c):not(.ld){text-align:right}
 .row .meta em{display:none}
 .row .meta .c{justify-self:start;max-width:100%}
 .row .big{font-size:18px;text-align:right}
 .row .bar{margin:0}
 .tc .hd .r{text-align:right}
}
.dl{display:inline-flex;align-items:center;gap:8px;margin-top:14px;font-weight:700;font-size:15px;background:var(--chip);color:var(--ink);padding:9px 14px;border-radius:10px}
.dl:hover{text-decoration:none;background:var(--line)}
.note{font-size:13px;color:var(--mut);margin-top:10px}
.cta{margin:36px 0;border-radius:20px;background:#17171a;color:#fff;padding:26px 20px;position:relative;overflow:hidden}
@media (prefers-color-scheme:dark){.cta{background:#1d1d22;border:1px solid var(--line)}}
.cta h2{color:#fff}.cta p{color:#d4d4d8;margin:6px 0 16px;max-width:640px}
.fresh{margin:16px 0 0;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px;font-size:15px}
.fresh a{font-weight:800;white-space:nowrap}
.fresh .snap{margin-top:6px;font-size:13px;color:var(--mut);font-variant-numeric:tabular-nums}
.fresh .snap b{color:var(--ink)}
.hcta{margin-top:18px;display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px}
.hbtn{display:inline-flex;align-items:center;gap:8px;background:#fff;color:#c2410c;font-weight:850;font-size:17px;padding:14px 20px;border-radius:14px;box-shadow:0 8px 24px rgba(80,20,0,.28);letter-spacing:-.01em}
.hbtn:hover{text-decoration:none;transform:translateY(-1px)}
.hcta small{font-size:13px;opacity:.92;font-weight:600;max-width:300px;line-height:1.35}
@media(max-width:480px){.hbtn{width:100%;justify-content:center}}
.rbtn{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin:14px 0 0;background:var(--card);border:1.5px solid var(--o);border-radius:14px;padding:12px 14px}
.rbtn span{font-size:14px;color:var(--mut);flex:1 1 220px}
.rbtn a{background:var(--o);color:#fff;font-weight:800;padding:10px 16px;border-radius:10px;white-space:nowrap}
.rbtn a:hover{text-decoration:none;filter:brightness(1.06)}
.more50{border-style:dashed}
.more50 span b{color:var(--ink)}
.nc .more{display:block;margin-top:10px;font-weight:800;font-size:14px}
.btn{display:inline-block;background:var(--o);color:#fff;font-weight:800;padding:13px 20px;border-radius:12px;font-size:16px}
.btn:hover{text-decoration:none;filter:brightness(1.06)}
.btn.ghost{background:transparent;border:1px solid #52525b;margin-left:8px;color:#fff}
.cta .disc{font-size:12.5px;color:#a1a1aa;margin-top:14px}
.niche{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media(min-width:760px){.niche{grid-template-columns:repeat(2,minmax(0,1fr))}}
.nc{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.nc h3{margin:0;font-size:19px;letter-spacing:-.01em}
.nc .from{font-size:13px;color:var(--mut);margin-bottom:10px}
.nc .stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}
.nc .stats div{background:var(--chip);border-radius:10px;padding:8px}
.nc .stats b{display:block;font-size:19px;font-weight:850;color:var(--o);font-variant-numeric:tabular-nums}
.nc .stats span{font-size:12px;color:var(--mut)}
.bands{display:flex;height:26px;border-radius:8px;overflow:hidden;font-size:11px;font-weight:700;color:#fff}
.bands i{display:flex;align-items:center;justify-content:center;font-style:normal;min-width:0;overflow:hidden;white-space:nowrap}
.legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:var(--mut);margin:6px 0 10px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:4px;vertical-align:-1px}
.facts{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:13px;color:var(--mut)}.facts b{color:var(--ink)}
footer{border-top:1px solid var(--line);margin-top:30px;padding:22px 0 40px;color:var(--mut);font-size:13.5px}
footer p{margin:0 0 8px}
a.track{font-size:12.5px;font-weight:600;color:var(--o);text-decoration:underline;text-underline-offset:2px}
.row .meta a.track{white-space:nowrap}
.method{font-size:14px;color:var(--mut)}
.method h3{color:var(--ink);font-size:16px;margin:16px 0 4px}
"""

PULSE_SVG = ('<svg class="pulse" viewBox="0 0 1200 90" preserveAspectRatio="none" aria-hidden="true">'
             '<polyline fill="none" stroke="#fff" stroke-width="3" stroke-linejoin="round" '
             'points="0,60 380,60 395,70 410,20 425,82 440,60 520,60 535,12 552,84 568,60 650,60 666,8 684,86 700,60 '
             '780,60 860,60 930,30 950,38 1040,6 1200,6"/></svg>')

BAND_COLORS = ["#ffb27a", "#ff8a3d", "#FD5E02", "#b83f00"]

BUILDER = "run.html"
RUN_FALLBACK = R + "site-run"
# NAV-1 (Mark t623u): Home, AI, Daily Movers, Fastest-growing niches first (TR nav and home cards follow the same order).
NAV = [("index.html", "Home"), ("ai.html", "✦ AI"), ("movers/", "⚡ Daily Movers"), ("movers/#niches", "📈 Fastest-growing niches"),
       ("run.html", "★ Custom report"), ("categories.html", "Hot Categories"),
       ("rising.html", "Rising Shops"), ("breakouts.html", "Breakouts"), ("niche.html", "Niche Prices"),
       ("compare.html", "⇄ Compare")]   # COMPARE-1 (Mark t648u): last tab, existing order unchanged


def nav_items(ctx):
    """NAV entries whose page exists; the niches tab needs /movers/ plus a niche list on the newest day."""
    pg = ctx["pages"]
    return [(h, t) for h, t in NAV if h in pg or (h == "movers/#niches" and "movers/" in pg and dm_has_niches())]


# ---------------------------------------------------------------- TR-1: Turkish home (/tr/)
# Mark t607u (2026-10-08): a Turkish home at /tr/ built from config/i18n/tr.json (strings only). Every number comes from the
# same snapshot as the English home, so the daily publish keeps /tr/ current. LANG-2 (t627u): every page is translated
# now (see loc_page and friends below). check_tr() runs the Turkish copy rules (see TR_BANNED / TR_COVERAGE) and pins the TR price line to the
# exact $/¢ amounts of the English home CTA, so a price change on the English side fails the build until tr.json follows.
I18N_DIR = os.path.join(ROOT, "config", "i18n")
TR_PATH = "tr/"


def load_tr():
    return load_loc("tr")


# LANG-1 (Mark t624u, 2026-10-08): ONE language button (globe + current language) at the top right of every page, no
# side-by-side "EN · TR" links. Locales are static pages: /, /fr/, /tr/ (home) and /movers/, /fr/movers/, /tr/movers/.
# Picking a language opens the same page in that language (pages without a translation open that language's home),
# remembers the choice in localStorage, and only a visitor who picked a language is ever redirected: on entry from
# another site, never on internal clicks, never for bots/link previews (no stored choice, UA filter).
LOCALES = [("en", "", "English"), ("fr", "fr/", "Français"), ("tr", "tr/", "Türkçe")]
LOC_PATH = {k: p for k, p, _ in LOCALES}
FR_PATH = "fr/"
TRANSLATED = {"home": "", "movers": "movers/"}   # page key -> path under each locale root
# LANG-2 (Mark t627u): every public page exists in every language, so a page key is also just its path under the locale
# root ("ai.html", "run.html", "rising.html", "niche.html", "movers/<day>/"); "home"/"movers" stay as aliases.


def loc_rel(key):
    return TRANSLATED.get(key, key)
GLOBE = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/>'
         '<path d="M2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>')


def load_loc(lang):
    return json.load(open(os.path.join(I18N_DIR, f"{lang}.json"), encoding="utf-8"))


def loc_url(lang, key):
    """Root-relative URL of a translated page in a locale."""
    return "/" + LOC_PATH[lang] + loc_rel(key)


def lang_menu(cur, key=None, self_href="/"):
    """The language button. key = TRANSLATED page key (same page in every language) or None (untranslated English page:
    the other languages open their home)."""
    names = {k: nm for k, _, nm in LOCALES}
    lab = {"en": "Language", "fr": "Langue", "tr": "Dil"}[cur]
    items = []
    for lg, _, nm in LOCALES:
        href = loc_url(lg, key) if key is not None else (self_href if lg == cur else loc_url(lg, "home"))
        cur_ = ' aria-current="true"' if lg == cur else ""
        items.append(f'<li><a href="{href}" hreflang="{lg}" lang="{lg}" data-lang="{lg}"{" data-k=1" if key is not None else ""}{cur_}>{nm}</a></li>')
    return (f'<details class="lsel"><summary aria-label="{lab}: {names[cur]}">{GLOBE}<span class="ln">{names[cur]}</span>'
            f'<span class="lc">{cur.upper()}</span><span class="cv">▼</span></summary><ul>{"".join(items)}</ul></details>')


# LANG-2: switching keeps the query string (?me=1, ?test=1, ?type=…) and the #anchor.
LANG_JS = ("<script>(function(){var d=document.querySelector('.lsel');if(!d)return;"
           "d.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[data-lang]');if(!a)return;"
           "try{localStorage.setItem('ep_lang',a.getAttribute('data-lang'))}catch(x){}"
           "if(a.hasAttribute('data-k')){a.href=a.href.split(/[?#]/)[0]+location.search+location.hash}});"
           "document.addEventListener('click',function(e){if(d.open&&!d.contains(e.target))d.open=false});"
           "document.addEventListener('keydown',function(e){if(e.key==='Escape')d.open=false})})();</script>")


def lang_redirect_js(cur, key):
    """Head script for translated pages: a visitor who picked another language (localStorage) and arrives from outside
    the site goes to the same page in that language. No stored choice (bots, first visit) = no redirect."""
    alts = json.dumps({lg: loc_url(lg, key) for lg, _, _ in LOCALES})
    return ("<script>(function(){try{var p=localStorage.getItem('ep_lang'),c='" + cur + "',m=" + alts + ";"
            "if(!p||p===c||!m[p]||navigator.webdriver||/bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|whatsapp|telegram|discord|slack/i.test(navigator.userAgent))return;"
            "var r=document.referrer;if(r&&new URL(r).host===location.host)return;"
            "window.__epr=1;location.replace(m[p]+location.search+location.hash)}catch(e){}})();</script>")


def hreflang_links(key="home"):
    return "".join(f'<link rel="alternate" hreflang="{lg}" href="{SITE_URL}{p}{loc_rel(key)}">' for lg, p, _ in LOCALES) + \
        f'<link rel="alternate" hreflang="x-default" href="{SITE_URL}{loc_rel(key)}">'


def n_loc(x, lang="en"):
    s_ = f"{int(x):,}"
    return s_.replace(",", ".") if lang == "tr" else (s_.replace(",", "\u00a0") if lang == "fr" else s_)


def plus_loc(x, lang="en"):
    return "+" + n_loc(x, lang)


def pct_loc(x, d=0, lang="en"):
    v = f"{x * 100:.{d}f}"
    return "%" + v.replace(".", ",") if lang == "tr" else (v.replace(".", ",") + "\u00a0%" if lang == "fr" else v + "%")


def dec_loc(x, d=1, lang="en"):
    return f"{x:.{d}f}".replace(".", ",") if lang in ("tr", "fr") else f"{x:.{d}f}"


def date_loc(iso, T):
    d_ = dt.date.fromisoformat(iso)
    return f"{d_.day} {T['months'][d_.month - 1]} {d_.year}"


def loc_niche(r, T):
    return T["movers"].get("niche_names", {}).get(r["category"].split(" > ")[-1].strip().lower(), r["niche"])


def cat_loc(cat, T):
    """Category leaf in the page language (config/i18n/<lang>.json movers.niche_names); Etsy's English name otherwise."""
    if cat == "unknown":
        return T["unknown_cat"]
    k = cat.split(" > ")[-1].strip()
    return T.get("movers", {}).get("niche_names", {}).get(k.lower()) or leaf(cat)


def n_tr(x):
    return n_loc(x, "tr")


def plus_tr(x):
    return plus_loc(x, "tr")


def pct_tr(x, d=0):
    return pct_loc(x, d, "tr")


def dec_tr(x, d=1):
    return dec_loc(x, d, "tr")


def date_tr(iso, T):
    return date_loc(iso, T)


MONEY_RX = re.compile(r"\$[\d][\d,]*(?:\.\d+)?|\d+(?:\.\d+)?\s?¢")


def money_tokens(text, lang="en"):
    t = html.unescape(re.sub(r"<[^>]+>", " ", text))
    if lang == "fr":
        t = re.sub(r"(\d),(\d)", r"\1.\2", t.replace("\u00a0", " "))
        t = re.sub(r"(\d+(?:\.\d+)?) ?\$", r"$\1", t)
    return sorted(set(x.replace(" ", "") for x in MONEY_RX.findall(t)))


def page(name, title, desc, body, ctx, hero=None, scripts="", footer_date=None):
    nav = "".join(f'<a href="{h}"{" class=on" if h == name else ""}>{t}</a>' for h, t in nav_items(ctx))
    if name == "index.html" and os.path.isfile(os.path.join(ROOT, "home", "index.html")):
        first_end = nav.find("</a>")
        home_nav = '<a href="/home/" style="background:var(--o);color:#fff">Free seller home base</a>'
        nav = nav[:first_end + 4] + home_nav + nav[first_end + 4:] if first_end >= 0 else home_nav + nav
    url = SITE_URL + ("" if name == "index.html" else name)
    rel_ = "" if name == "index.html" else name
    og = SITE_URL + "og.png?v=" + ctx["cut"]
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{url}">
{hreflang_links(rel_) + lang_redirect_js("en", rel_)}
<meta name="theme-color" content="{ORANGE}">
<link rel="icon" href="assets/favicon.ico" sizes="any"><link rel="icon" type="image/png" sizes="32x32" href="assets/favicon-32.png">
<link rel="apple-touch-icon" href="assets/apple-touch-icon.png">
<meta property="og:type" content="website"><meta property="og:site_name" content="Etsy Pulse">
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{og}">
<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:site" content="@EtsyPulse">
<meta name="twitter:title" content="{E(title)}"><meta name="twitter:description" content="{E(desc)}">
<meta name="twitter:image" content="{og}">
<script type="application/ld+json">{json.dumps(ctx["ld"], ensure_ascii=False)}</script>
<style>{CSS}</style>
<link rel="stylesheet" href="assets/builder.css?v={ctx['cut']}-b1">
</head><body>
<header class="top"><div class="wrap"><a class="brand" href="index.html"><img src="assets/logo-96.png" alt="" width="30" height="30">Etsy Pulse</a>
<a class="x" href="{X_URL}" rel="noopener"><span class="fw">Follow </span>@EtsyPulse</a>{lang_menu("en", rel_)}</div></header>
<nav class="tabs" aria-label="Reports"><div class="wrap">{nav}</div></nav>
{hero or ""}
<main class="wrap">
{body}
{"" if name == BUILDER else cta(ctx)}
</main>
<footer><div class="wrap">
<p><b>Etsy Pulse</b> is published by publicrecords, and the data comes from our own tools: the publicrecords Etsy Shop Sales Tracker panel
(public shop sales counters) and the publicrecords Etsy Search Scraper on Apify. We built them and we sell them, so weigh the links accordingly.</p>
{track_shop_footer_p("en")}
<p>Movers cut {E(footer_date if footer_date is not None else ctx['snap'])} (counters read through {E(footer_date if footer_date is not None else ctx['snap'])}). Not affiliated with, endorsed by, or sponsored by Etsy, Inc.
Etsy is a trademark of Etsy, Inc.</p>
</div></footer>
{LANG_JS}
{view_js(name)}
{scripts}
</body></html>
"""


def cta(ctx):
    return f"""<section class="cta">
<h2>Run this on any niche</h2>
<p>Every number here comes from public Etsy data our tools collect. Run the same report for your own keyword or your
competitors' shops, right here: charts, plain-English takeaways and a spreadsheet in a few minutes. No code, no API keys.</p>
<a class="btn" href="{BUILDER}?type=niche&amp;from=cta">Make a niche report</a><a class="btn ghost" href="{BUILDER}?type=rivals&amp;from=cta">Compare competitor shops</a>
<!-- MEMO-1e 3d (2026-10-28): no price on the button line; the dated price lives in the one cost section, ai.html#cost -->
<div class="disc">Runs our tools (publicrecords on Apify) on your own Apify account after a free sign-in. Pay per result: see <a href="/ai.html#cost">what a report costs</a> (one dated price, with the Store pricing link). If Etsy blocks a search, you get the most recent cached results, clearly dated, at the same rate; if there's nothing cached, you pay nothing. Apify's free plan includes $5 of usage a month.</div>
</section>"""


def homebase_cta():
    if not os.path.isfile(os.path.join(ROOT, "home", "index.html")):
        return ""
    # Old-theme styling (Mark, 2027-01-01 17:10 ET): white card like the site's KPI cards, dark button like the hero "Get my report" button.
    return ('<div id="homebase-cta" style="margin:18px 0 0;padding:16px 18px;background:#fff;color:#17171a;border-radius:16px;'
            'box-shadow:0 8px 24px rgba(80,20,0,.25);'
            'display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px">'
            '<div style="flex:1 1 260px"><div style="font-size:19px;font-weight:850;letter-spacing:-.01em">Free seller home base for your Etsy shop</div>'
            '<div style="font-size:15px;margin-top:3px;color:#62626b">See where your shop ranks among shops that sell the same things, free for a week. No email, card, or password needed.</div></div>'
            '<a href="/home/" style="display:inline-block;background:#17171a;color:#fff;font-weight:850;font-size:17px;padding:14px 20px;'
            'border-radius:14px;text-decoration:none;white-space:nowrap">Start your free week &rarr;</a></div>')


def hero_cta():
    return (f'<form class="qform" action="{BUILDER}" method="get" role="search">'
            '<input name="q" type="search" placeholder="Type a niche, e.g. ceramic mug" aria-label="Your Etsy niche or keyword" enterkeyhint="go" autocomplete="off">'
            '<input type="hidden" name="from" value="hero"><button type="submit">Get my report →</button></form>'
            '<div class="qsub">Live Etsy data on your keyword: prices, Bestseller badges, top shops, spreadsheet. Free Apify sign-in, no code, '
            f'pay per result. <a href="{RUN_FALLBACK}" rel="noopener">Or open it on Apify</a></div>')


REPORT_TYPE = {"site-movers": "velocity", "site-categories": "category", "site-rising": "category", "site-niche": "niche"}


def report_btn(slug, actor_label, text):
    return (f'<div class="rbtn"><span>{text}</span>'
            f'<a href="{BUILDER}?type={REPORT_TYPE.get(slug, "niche")}&amp;from={slug}">Run this report yourself →</a></div>'
            f'<p class="note" style="margin-top:6px">Runs it right here with our {actor_label}: free Apify sign-in, no code, pay per result.</p>')


def q(params):
    from urllib.parse import urlencode
    return BUILDER + "?" + html.escape(urlencode(params, doseq=True))


def custom_links(meta):
    """Builder links that rebuild the top 50 of each shop report (Shop Sales Tracker on the visitor's account).
    Settings come from meta.json["custom_report"], computed at export time from the snapshot the tracker serves."""
    cr = meta.get("custom_report") or {}
    field, ms = cr.get("rank_field", "sales_per_day"), cr.get("min_sales", meta.get("min_lifetime_sales", 500))

    def base(part, src, extra=None):
        p = [("type", "category")] + (extra or []) + [("f-minsales", ms), ("f-maxshops", part.get("max_shops") or CUSTOM_N),
                                                       ("rank", field), ("dir", "top"), ("n", CUSTOM_N)]
        return p + [("from", src)]

    mv, rs = cr.get("movers") or {}, cr.get("rising") or {}
    out = {"movers": {"ready": bool(mv.get("ready")), "url": q(base(mv, "site-movers-top50", [("category", "")]))},
           "rising": {"ready": bool(rs.get("ready")),
                      "url": q(base(rs, "site-rising-top50", [("category", "")]) + [("filter", f"sales_count:<=:{rs.get('max_sales', 999)}")])},
           "categories": {}}
    for cat, part in (cr.get("categories") or {}).items():
        out["categories"][cat] = {"ready": bool(part.get("ready")),
                                  "url": q(base(part, "site-categories-top50", [("category", part["tracker_value"])]))}
    return out


def niche_link(keyword=None, src="site-niche-top50"):
    p = [("type", "niche")] + ([("q", keyword)] if keyword else []) + [("f-perkw", CUSTOM_N), ("f-sort", "relevance"),
                                                                       ("f-region", "US"), ("f-fill", 1), ("from", src)]
    return q(p)


def more50(link, what="", ready=True, src="site"):
    if ready:
        return (f'<div class="rbtn more50"><span><b>Want the top {CUSTOM_N}{what}, or a different niche?</b> This free list stops at '
                f'{PUBLIC_N}. Your own report opens with everything already set up: sign in with Apify and press Run.</span>'
                f'<a href="{link}">Run your own report →</a></div>')
    return (f'<div class="rbtn more50"><span><b>Want the top {CUSTOM_N}?</b> This free list stops at {PUBLIC_N}. A custom top-{CUSTOM_N} '
            f'run of this report isn\'t ready yet, because our Shop Sales Tracker doesn\'t return weekly sales gains yet. '
            f'You can run a live report on any niche today.</span>'
            f'<a href="{niche_link(src=src + "-top50-niche")}">Run a niche report →</a></div>')


def publish_cfg():
    try:
        return json.load(open(os.path.join(ROOT, "config", "publish.json"), encoding="utf-8"))
    except FileNotFoundError:
        return {"publish": "daily_on_new_snapshot", "niche_cadence_days": 7}


def cadence_word(kind="panel"):
    """DAILY-1: shop reports publish every day a newer complete snapshot lands (scripts/box_refresh.py); the niche price
    snapshot (a paid search run) stays weekly. No promised next-refresh date: a skipped (incomplete) snapshot would break it."""
    c = publish_cfg()
    if kind == "niche":
        n = c.get("niche_cadence_days", 7)
        return "weekly" if n == 7 else f"every {n} days"
    return "daily" if c.get("publish") == "daily_on_new_snapshot" else "weekly"


def niche_window_held(D, newest):
    """The producer held the niche ranking when its exact window starts more than one day before the snapshot."""
    start = D["meta"].get("niche_from_date")
    return bool(start and (newest - dt.date.fromisoformat(start)).days > 1)


def niche_prices_fresh(N, newest):
    """Publish Niche Prices only through the seven-day capture horizon; an old capture is not buyer-facing."""
    if not N:
        return False
    captured = dt.date.fromisoformat((N["meta"].get("captured_at") or N["cut"])[:10])
    return (newest - captured).days <= publish_cfg().get("niche_cadence_days", 7)


def niche_age_phrase(N, newest, date_txt=None):
    """SITE-UNSTICK-1 (MEMO-1f row 1a, 2026-11-01): the niche line is computed from its capture date. Capture no more than
    niche_cadence_days + 1 days older than the newest snapshot: 'captured <date>, refreshed weekly'; older: 'captured <date>,
    held — refresh paused' (no next-refresh date, so a paused refresh never leaves a date that has already passed).
    The same limit held_check.cadence_ok() applies; the held check itself is unchanged."""
    cap = dt.date.fromisoformat((N["meta"].get("captured_at") or N["cut"])[:10])
    shown = date_txt or nice_date(cap.isoformat())
    if newest is not None and (newest - cap).days > publish_cfg().get("niche_cadence_days", 7) + 1:
        return f"captured {shown}, held — refresh paused"
    return f"captured {shown}, refreshed {cadence_word('niche')}"


def niche_cadence_sentence(N, newest=None):
    """Home 'Niche prices' paragraph: the capture date carries its cadence (or its held label) in the same sentence.
    No next-refresh date and no Apify run ID (MEMO-1f: buyer pages carry no run IDs and no dates that have passed)."""
    return f"Niche keywords: this set was {niche_age_phrase(N, newest)}, with our Etsy Search Scraper."


def cov_of(meta):
    """Coverage numbers from meta.json (written by export_panel_cut.py at publish time). Never hardcoded."""
    c = dict(meta.get("coverage") or {})
    c.setdefault("panel_shops", meta.get("panel_shops"))
    c.setdefault("shops_read_once", meta.get("snapshot_rows"))
    c.setdefault("shops_measured", None)
    c.setdefault("series", [])
    c["gaining"] = meta.get("shops_with_gain_any_size")
    c["ranked"] = meta.get("shops_with_gain_ge_min")
    return c


def growth_phrase(series, key):
    """'up from M on <date>' using the most recent earlier date whose value differs; None if no change on record."""
    if not series:
        return None
    v = series[-1][key]
    for row in reversed(series[:-1]):
        if row[key] != v:
            word = "up" if v > row[key] else "down"
            return f"{word} from {n(row[key])} on {nice_date(row['date'])}"
    return None


def coverage_line(meta):
    """t619u: no shop-coverage counts in public copy (panel size, measured, read-once). A plain line only."""
    return "New shops get a sales figure after their second daily read."


def tracked_count(meta):
    """SITE-2 (Mark t683u): live tracked-shop count = snapshot_rows of the published snapshot manifest (meta.json,
    written by export_panel_cut.py from HF latest.json each daily publish). Never hardcoded; None if missing."""
    v = meta.get("snapshot_rows") or (meta.get("coverage") or {}).get("shops_read_once")
    return int(v) if v else None


def tracking_chip(meta):
    v = tracked_count(meta)
    return f'<span class="trk">Tracking {v:,} Etsy shops</span>' if v else ""


def coverage_short(meta):
    """t619u: removed from the home hero ('Another N have one read so far and need a second...'). Kept as a no-op."""
    return ""


def fresh_box(snapshot_label, rows_label, cut, kind="panel"):
    what = "This free report refreshes" if kind == "niche" else "Free reports refresh"
    when = "when new sales counters land" if cadence_word(kind) == "daily" else ""
    return (f'<div class="fresh"><div><b>{what} {cadence_word(kind)}{(" " + when) if when else ""}.</b> Want current Etsy data for your own niche or shops? '
            f'<a href="{BUILDER}?from=fresh">Run a report →</a></div>'
            f'<div class="snap">Snapshot <b>{E(snapshot_label)}</b> · <b>{E(rows_label)}</b> · refreshed {cadence_word(kind)}</div></div>')


def insights_block(items, title="What this means for sellers"):
    if not items:
        return ""
    lis = "".join(f"<li>{x}</li>" for x in items)
    return f'<div class="insights"><h3>{title}</h3><ul>{lis}</ul></div>'


def shop_rows(rows, maxv, cols_label, extra=None):
    hd = ('<div class="hd" role="row"><span>#</span><span>Shop</span><span>Category</span>'
          '<span class="r">Lifetime</span><span class="r">Week vs lifetime</span><span>Momentum</span>'
          '<span class="r">7-day sales</span></div>')
    out = [hd]
    for r in rows:
        w = max(2, round(100 * r["sales_7d_delta"] / maxv)) if maxv else 0
        cat = "Unknown" if r["category"] == "unknown" else leaf(r["category"])
        days = r.get("days_observed")
        title = f"{r['category']}; measured over {days} days, scaled to 7" if days and days < 7 else r["category"]
        cls = "row top3" if r["rank"] <= 3 else "row"
        out.append(
            f'<div class="{cls}" role="row"><span class="rk">{r["rank"]}</span>'
            f'<a class="nm" href="{E(r["shop_url"])}" rel="nofollow noopener">{E(r["shop_name"])}</a>'
            f'<span class="meta"><span class="c" title="{E(title)}">{E(cat)}</span>{track_shop_a("en", None, r["shop_name"])}'
            f'<span><b>{n(r["sales_total"])}</b><em> lifetime</em></span>'
            f'<span><em>week = </em><b>{r["gain_pct_of_lifetime"]:.1f}%</b><em> of lifetime</em></span></span>'
            f'<span class="bar"><i style="width:{w}%"></i></span>'
            f'<span class="big">{plus(r["sales_7d_delta"])}</span></div>')
    cols = "34px minmax(150px,1.3fr) minmax(140px,1.2fr) 90px 120px minmax(80px,.8fr) 90px"
    return f'<div class="tc" role="table" style="--cols:{cols}">{"".join(out)}</div>'


def fix_desktop_order():
    # desktop: rank | name | category | lifetime | pct | bar | big  -> handled by DOM order + display:contents
    return ""


def cat_rows(rows):
    maxv = rows[0]["total_7d_delta"] if rows else 1
    hd = ('<div class="hd" role="row"><span>#</span><span>Category</span><span>Department</span>'
          '<span class="r">Shops gaining</span><span class="r">Typical shop</span><span>Leader</span>'
          '<span class="r">7-day sales</span></div>')
    out = [hd]
    for r in rows:
        w = max(2, round(100 * r["total_7d_delta"] / maxv))
        cls = "row top3" if r["rank"] <= 3 else "row"
        out.append(
            f'<div class="{cls}" role="row"><span class="rk">{r["rank"]}</span>'
            f'<span class="nm" title="{E(r["category"])}">{E(leaf(r["category"]))}</span>'
            f'<span class="meta"><span class="c">{E(dept(r["category"]))}</span>'
            f'<span><b>{r["shops_moving"]}</b><em> shops gaining</em></span>'
            f'<span><em>typical shop </em><b>{plus(r["median_7d_delta"])}</b></span>'
            f'<span class="ld"><em>leader </em><a href="{E(r["top_shop_url"])}" rel="nofollow noopener">{E(r["top_shop"])}</a> '
            f'<b>{plus(r["top_shop_7d_delta"])}</b></span></span>'
            f'<span class="big">{plus(r["total_7d_delta"])}</span></div>')
    cols = "34px minmax(160px,1.4fr) 130px 120px 110px minmax(180px,1.4fr) 90px"
    return f'<div class="tc cat" role="table" style="--cols:{cols}">{"".join(out)}</div>'


PLAIN_HEADERS = {"price_median": "typical_price", "price_p25": "most_charge_from", "price_p75": "most_charge_to",
                 "median_shop_reviews": "typical_shop_reviews", "median_7d_delta": "typical_shop_gain_7d",
                 "listings": "top_results_checked"}


def write_public_csv(path, rows):
    """Public download: same rows, headers in plain words (no 'median' / 'p25' jargon)."""
    if not rows:
        open(path, "w").write("")
        return
    fields = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow([PLAIN_HEADERS.get(f, f) for f in fields])
        for r in rows:
            w.writerow([r.get(f, "") for f in fields])


def dl(href, label):
    return f'<a class="dl" href="{href}" download>⬇ {label}</a>'


# ---------------------------------------------------------------- og image
def og_image(out_dir, D):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("Pillow missing: og.png skipped")
        return False
    font_path = os.path.join(ROOT, "scripts", "fonts", "Inter.ttf")

    def F(size, weight="Bold"):
        f = ImageFont.truetype(font_path, size)
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
        return f

    W, H = 1200, 630
    im = Image.new("RGB", (W, H), ORANGE)
    d = ImageDraw.Draw(im)
    for x in range(W):  # subtle gradient
        t = x / W
        d.line([(x, 0), (x, H)], fill=(253, int(94 + 28 * (1 - abs(t - .5) * 2)), int(2 + 20 * (1 - t))))
    pts = [(0, 552), (400, 552), (418, 566), (438, 522), (458, 586), (476, 552), (600, 552), (620, 518),
           (642, 588), (660, 552), (820, 552), (930, 540), (950, 546), (1090, 524)]
    d.line(pts, fill=(255, 255, 255), width=5, joint="curve")
    d.polygon([(1088, 512), (1124, 520), (1094, 540)], fill="white")
    logo = Image.open(os.path.join(ROOT, "assets", "icon-192.png")).resize((84, 84))
    mask = Image.new("L", (84, 84), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, 84, 84], 18, fill=255)
    ring = Image.new("RGB", (92, 92), "white")
    rmask = Image.new("L", (92, 92), 0)
    ImageDraw.Draw(rmask).rounded_rectangle([0, 0, 92, 92], 22, fill=255)
    im.paste(ring, (60, 52), rmask)
    im.paste(logo, (64, 56), mask)
    d.text((172, 62), "Etsy Pulse", font=F(46, "ExtraBold"), fill="white")
    d.text((174, 116), dm_win(D), font=F(26, "Medium"), fill=(255, 236, 222))
    d.text((60, 176), f"Etsy's biggest movers, {short_date(D['day'])}", font=F(54, "ExtraBold"), fill="white")
    y = 262
    for r in D["movers"][:3]:   # EXACT-1: exact counter pairs only
        d.rounded_rectangle([60, y, 1140, y + 72], 16, fill=(255, 255, 255))
        d.text((84, y + 16), f"#{r['rank']}", font=F(34, "ExtraBold"), fill=ORANGE)
        name = r["shop_name"] if len(r["shop_name"]) <= 24 else r["shop_name"][:23] + "…"
        d.text((160, y + 16), name, font=F(34, "Bold"), fill=(23, 23, 26))
        cat = leaf(r["category"])[:28] if r["category"] and r["category"] != "unknown" else ""   # no "Unknown" label on the card
        nb = d.textbbox((0, 0), name, font=F(34, "Bold"))[2]
        d.text((176 + nb, y + 24), cat, font=F(24, "Medium"), fill=(113, 113, 122))
        val = f"+{r['sales_added']:,}"
        vw = d.textbbox((0, 0), val, font=F(38, "ExtraBold"))[2]
        d.text((1116 - vw, y + 13), val, font=F(38, "ExtraBold"), fill=ORANGE)
        y += 86
    # DAILY-1: no shop-coverage count on the social card (X shows it under posts that quote other numbers).
    d.text((60, 560), "From public Etsy sales counters",
           font=F(22, "Medium"), fill=(255, 236, 222))
    d.text((60, 596), "data by publicrecords (our tool) · not affiliated with Etsy", font=F(22, "Medium"),
           fill=(255, 236, 222))
    im.save(os.path.join(out_dir, "og.png"), optimize=True)
    return True


# ---------------------------------------------------------------- AI page (ai.html): Apify MCP server with our two Actors preselected
# Sources (checked 2026-10-07): docs.apify.com/platform/integrations/mcp (URL + ?tools= selection, OAuth sign-in),
# docs.apify.com/platform/integrations/claude-desktop (custom connector; direct "Add custom connector" dialog link),
# docs.apify.com/platform/integrations/chatgpt (Developer mode -> Create app, OAuth), mcp.apify.com configurator
# (Cursor cursor:// and VS Code vscode:mcp/install buttons, ?tools= and ?client= prefill), cursor.com/docs/context/mcp/install-links.
MCP_TOOLS = "publicrecords/etsy-search-scraper"
MCP_URL = "https://mcp.apify.com?tools=" + MCP_TOOLS
MCP_SETUP = "https://mcp.apify.com/?tools=" + MCP_TOOLS          # Apify's own setup page, our tools preselected
CLAUDE_ADD = "https://claude.ai/new?modal=add-custom-connector#settings/customize-connectors"
# BEACON-1: page links go through logged worker hand-offs that 302 to the exact URLs above (worker TARGETS keep them identical).
# MCP_URL itself stays direct: it is the address people copy/paste into their AI app (copies are counted by the ai-copy beacon).
MCP_SETUP_LINK = R + "ai-mcp-connect"
CLAUDE_ADD_LINK = R + "ai-claude-connect"
CHATGPT_SETTINGS = "https://chatgpt.com/#settings/Connectors"
# AI-PAGE-2 (t570u): a client is named on the page only after a committed real-test pass on that client and surface.
# claude: PASS on claude.ai web (Mark's account, 2026-10-07 23:50Z; Search run NbmK5QVMvSggPpUIi, 26.9 s, 12 rows;
# lookup_shops 3 calls). The Claude iPhone app fails at "add connector". chatgpt / cursor / vscode: no pass yet, so their
# cards, hero and meta mentions stay off. Re-enable a client by adding its key here (check_public enforces the rest).
TESTED_CLIENTS = ["claude"]
CLIENT_NAMES = {"claude": "Claude", "chatgpt": "ChatGPT", "cursor": "Cursor", "vscode": "VS Code"}
# Names that must not appear in ai.html's visible text unless their client is tested (other apps are not named at all).
CLIENT_NAME_RX = {"chatgpt": r"ChatGPT|OpenAI", "cursor": r"\bCursor\b", "vscode": r"VS ?Code|Copilot",
                  "other": r"\bCodex\b|Claude Code|\bWindsurf\b|\bGemini\b"}


def tested_names():
    n = [CLIENT_NAMES[k] for k in TESTED_CLIENTS]
    return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " or " + n[-1]


def mcp_links():
    import base64
    from urllib.parse import quote
    cur = "cursor://anysphere.cursor-deeplink/mcp/install?name=etsy-pulse&config=" + quote(
        base64.b64encode(json.dumps({"url": MCP_URL}, separators=(",", ":")).encode()).decode())
    vsc = "vscode:mcp/install?" + quote(json.dumps({"name": "etsy-pulse", "url": MCP_URL}, separators=(",", ":")))
    return {"cursor": cur, "vscode": vsc}


AI_CSS = """
.aih .wrap{display:grid;gap:22px;align-items:center}
@media(min-width:900px){.aih .wrap{grid-template-columns:1fr 1.05fr}}
.aih video,.aih img.poster{width:100%;height:auto;border-radius:16px;box-shadow:0 16px 40px rgba(70,15,0,.35);display:block;background:#ff7a1f}
.steps3{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 0;padding:0;list-style:none;counter-reset:s}
.steps3 li{counter-increment:s;background:rgba(255,255,255,.18);border:1px solid rgba(255,255,255,.3);border-radius:999px;padding:6px 13px 6px 6px;font-weight:700;font-size:14.5px;display:flex;align-items:center;gap:8px}
.steps3 li:before{content:counter(s);background:#fff;color:#c2410c;border-radius:50%;width:24px;height:24px;display:inline-flex;align-items:center;justify-content:center;font-weight:850;font-size:13px}
.apps{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media(min-width:760px){.apps{grid-template-columns:repeat(2,minmax(0,1fr))}}
.app{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.app h3{margin:0 0 4px;font-size:19px}.app p{margin:4px 0 10px;color:var(--mut);font-size:14.5px}
.app ol{margin:6px 0 0;padding-left:20px;font-size:14.5px;color:var(--mut)}.app ol li{margin:0 0 4px}.app ol b{color:var(--ink)}
.app .acts{display:flex;flex-wrap:wrap;gap:8px}
.abtn{display:inline-flex;align-items:center;gap:6px;background:var(--o);color:#fff;font-weight:800;padding:10px 15px;border-radius:10px;font-size:15px;border:0;cursor:pointer;font-family:inherit}
.abtn:hover{text-decoration:none;filter:brightness(1.06)}
.abtn.ghost{background:var(--chip);color:var(--ink)}
.urlbox{display:flex;gap:8px;align-items:stretch;margin:12px 0 0;background:var(--card);border:1.5px solid var(--o);border-radius:12px;padding:6px 6px 6px 12px}
.urlbox code{flex:1;min-width:0;overflow-x:auto;white-space:nowrap;font-size:13.5px;align-self:center;scrollbar-width:thin}
.uses{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media(min-width:700px){.uses{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1000px){.uses{grid-template-columns:repeat(3,minmax(0,1fr))}}
.use{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.use h3{margin:0 0 4px;font-size:17px}.use p{margin:0 0 10px;color:var(--mut);font-size:14px}
.use q{display:block;background:var(--chip);border-radius:12px 12px 12px 4px;padding:10px 12px;font-size:14.5px;quotes:none;font-weight:600}
.use .f{margin-top:8px;font-size:12.5px;color:var(--mut)}
.convo{display:grid;gap:10px;max-width:760px}
.convo .u{justify-self:end;background:var(--o);color:#fff;font-weight:700;border-radius:16px 16px 4px 16px;padding:10px 14px;max-width:90%}
.convo .b{justify-self:start;background:var(--card);border:1px solid var(--line);border-radius:16px 16px 16px 4px;padding:12px 14px;max-width:96%;font-size:15px}
.convo .b ul{margin:6px 0 0;padding-left:18px}.convo .b li{margin:0 0 3px}
.convo .t{font-size:12.5px;color:var(--mut)}
.costs{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
@media(min-width:760px){.costs{grid-template-columns:repeat(3,minmax(0,1fr))}}
.costs div{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px}
.costs b{display:block;font-size:16px;margin-bottom:4px}.costs p{margin:0;color:var(--mut);font-size:14px}
.try{background:var(--card);border:1px dashed var(--line);border-radius:14px;padding:14px 16px;font-size:14.5px}
.try ul{margin:6px 0 0;padding-left:18px}
"""

AI_JS = """<script>
document.querySelectorAll('[data-copy]').forEach(function(b){b.addEventListener('click',function(){
var t=b.getAttribute('data-copy'),o=b.textContent;function ok(){b.textContent='Copied ✓';setTimeout(function(){b.textContent=o},1600)}
if(navigator.clipboard){navigator.clipboard.writeText(t).then(ok,function(){prompt('Copy this link:',t)})}else{prompt('Copy this link:',t)}
try{navigator.sendBeacon&&navigator.sendBeacon('https://publicrecords-redirect.publicrecords.workers.dev/e/ai-copy')}catch(e){}});});
</script>"""


def ai_page(ctx, files):
    L = mcp_links()
    copy = lambda label="Copy link": f'<button class="abtn" type="button" data-copy="{E(MCP_URL)}">{label}</button>'
    hero = f"""<div class="hero aih">{PULSE_SVG}<div class="wrap" style="padding-bottom:40px">
<div><div class="eyebrow">Etsy Pulse · AI</div>
<h1>Ask AI about any Etsy niche</h1>
<p class="lede">Connect our Etsy tools to {tested_names()}. Ask in plain words about any keyword or niche: your AI pulls fresh public Etsy search and shop data,
answers right in the chat, and turns it into a report when you ask.</p>
<ol class="steps3"><li>Click Connect</li><li>Sign in with Apify (free)</li><li>Ask your AI</li></ol>
<div class="hcta"><a class="hbtn" href="#connect">Connect your AI →</a><small>Runs on your own Apify account. Pay per result: see <a href="#cost">what it costs</a> below. If Etsy blocks a search, you get the most recent cached results, clearly dated, at the same rate; if there's nothing cached, you pay nothing.</small></div></div>
<div><video autoplay muted loop playsinline preload="metadata" poster="assets/ai/etsypulse-ai-wide-poster.png" width="1200" height="676"
aria-label="Demo: connect Etsy Pulse, sign in with Apify, ask AI who the top sellers are in a few Etsy niches and how Bestsellers price, using public Etsy search data, then get a report">
<source src="assets/ai/etsypulse-ai-wide.webm" type="video/webm"><source src="assets/ai/etsypulse-ai-wide.mp4" type="video/mp4">
<img class="poster" src="assets/ai/etsypulse-ai-wide-poster.png" alt="Demo: ask AI about any Etsy niche with Etsy Pulse, using public Etsy search data"></video></div>
</div></div>"""

    cards = {
        "claude": f"""<div class="app"><h3>Claude</h3><p>Connect on claude.ai in a browser first (the iPhone app can't add it yet).</p>
<div class="acts">{copy("1. Copy link")}<a class="abtn ghost" href="{E(CLAUDE_ADD_LINK)}" target="_blank" rel="noopener">2. Open Claude connectors →</a></div>
<ol><li>Name it <b>Etsy Pulse</b> and paste the link as the server URL.</li><li>Press <b>Add</b>, then <b>Connect</b>, and sign in with Apify.</li>
<li>In Claude: <b>Customize → Connectors → Etsy Pulse → set tools to Always allow.</b> One question uses 3 tools (run, check status, read results), so otherwise Claude stops to ask 3 times.</li></ol></div>""",
        "chatgpt": f"""<div class="app"><h3>ChatGPT</h3><p>Needs Developer mode (Plus, Pro, Business, Enterprise and Edu plans).</p>
<div class="acts">{copy("1. Copy link")}<a class="abtn ghost" href="{E(CHATGPT_SETTINGS)}" target="_blank" rel="noopener">2. Open ChatGPT settings →</a></div>
<ol><li>Go to <b>Apps</b> → <b>Create</b>. No Create button? Turn on <b>Developer mode</b> under Advanced.</li>
<li>Name it <b>Etsy Pulse</b>, paste the link, keep <b>OAuth</b>, press Create and sign in with Apify.</li></ol></div>""",
        "cursor": f"""<div class="app"><h3>Cursor</h3><p>One click adds it. Cursor opens and asks you to confirm.</p>
<div class="acts"><a class="abtn" href="{E(L['cursor'])}">Add to Cursor</a></div>
<ol><li>Then sign in with Apify when Cursor asks.</li></ol></div>""",
        "vscode": f"""<div class="app"><h3>VS Code</h3><p>One click adds it (Copilot agent mode).</p>
<div class="acts"><a class="abtn" href="{E(L['vscode'])}">Add to VS Code</a></div>
<ol><li>Then sign in with Apify when VS Code asks.</li></ol></div>""",
    }
    cards_html = "\n".join(cards[k] for k in TESTED_CLIENTS if k in cards)
    apps = f"""<section id="connect"><h2>Connect in a minute</h2>
<p class="sub">It's Apify's official MCP server (the standard way AI apps plug into tools) with our two Etsy tools already picked:
the Etsy Search Scraper. Copy the link below and follow the steps.</p>
<div class="urlbox"><code>{E(MCP_URL)}</code>{copy()}</div>
<div class="apps" style="margin-top:14px">
{cards_html}
</div>
<p class="note">Another AI app? <a href="{E(MCP_SETUP_LINK)}" target="_blank" rel="noopener">Open Apify's setup page</a> with our tools already picked.
We list an app here only after we've run a real question through it.</p></section>"""

    # AI-PAGE-2: copy-paste prompts stay small (one keyword, top 5-10, or one shop) so a first answer lands in about 30 s.
    # A 60-row, full-page first try dropped Mark's mobile connection. No multi-niche or many-row runs here.
    uses = [
        ("Top sellers", "Start here: one keyword, done in about 30 seconds.",
         "Top 5 ceramic mugs on Etsy: who sells them, what they charge, and which have a Bestseller badge?",
         "Uses: shop, price, Bestseller badge"),
        ("Price-check a listing", "See where your price sits against the top 10.",
         "I sell a personalized pet toy basket for $18. Pull the top 10 for “pet toy basket” and tell me where my price sits.",
         "Uses: price, position, free shipping"),
        ("Ads vs Bestsellers", "Who's paying to be there, and who earned it.",
         "For “ceramic mug”, which of the top 10 are paid ads and which have a Bestseller badge or Star Seller? What do the badge winners have in common?",
         "Uses: ad flag, Bestseller, Star Seller, reviews, rating"),
        ("Titles and tags", "Write like the listings that rank.",
         "Read the titles of the top 10 “scarf pin brooch” listings and write 3 title options and 13 tag ideas in the same style for mine.",
         "Uses: listing titles. Etsy tags aren't in the data, so tag ideas come from the titles."),
        ("Check one shop", "A quick look at one rival.",
         "Look up the Etsy shop [shop name]: total sales on its shop page, reviews, and how fast it's selling.",
         "Uses: Shop Sales Tracker (total sales, reviews, active listings; sales per day once a shop has been read twice)"),
        ("Charts and plans", "Turn answers into something you can use.",
         "Put that in a report: a price chart, the top shops, and a one-page plan for my first 10 listings.",
         "Your AI makes the chart or file from the rows our tools already returned."),
    ]
    uses_html = "".join(f'<div class="use"><h3>{E(t)}</h3><p>{E(d)}</p><q>{E(p)}</q><div class="f">{E(f)}</div></div>' for t, d, p, f in uses)

    S = files.get("ai_sample")
    convo, tryit_file, tryit_kw = "", "", "a ceramic mug"
    if S:
        M, R = S["meta"], S["rows"]
        kw = M["queries"][0]
        kws = kw if kw.endswith("s") else kw + "s"
        n = len(R)
        top = R[:10]
        when = dt.datetime.fromisoformat(M["finished_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/Toronto"))
        day = when.strftime("%b %-d, %Y")

        def tags(r):
            t = [x for x, on in (("Bestseller", r["bestseller"]), ("ad", r["is_ad"])) if on]
            return f" ({', '.join(t)})" if t else ""
        lis = "".join(f"<li>{r['position']}. {E(r['shop_name'])} <b>{money(r['price'])}</b>{tags(r)}</li>" for r in top)
        tp = [r["price"] for r in top]
        nb = sum(r["bestseller"] for r in top)
        na = sum(r["is_ad"] for r in top)
        B = [r["price"] for r in R if r["bestseller"]]
        O = [r["price"] for r in R if not r["bestseller"]]
        if B and O:
            from decimal import Decimal, ROUND_HALF_UP   # exact cents from the CSV strings (35.495 -> $35.50)
            avg = lambda xs: float((sum(Decimal(repr(x)) for x in xs) / len(xs)).quantize(Decimal("0.01"), ROUND_HALF_UP))
            ab, ao = avg(B), avg(O)
            lead = "Yes, on average." if ab > ao else "No, not on average."
            a2 = (f"{lead} {len(B)} of the {n} listings in the run have a Bestseller badge. Average price sellers charge:"
                  f"<ul><li>Bestseller: <b>{money(ab)}</b> ({money(min(B))} to {money(max(B))})</li>"
                  f"<li>The rest: <b>{money(ao)}</b> ({money(min(O))} to {money(max(O))})</li></ul>"
                  f'<div class="t">Small groups: {len(B)} badge listings vs {len(O)} others, from one search.</div>')
        else:
            a2 = f"All {n} listings in the run {'have' if B else 'lack'} a Bestseller badge, so there's nothing to compare."
        convo = f"""<section><h2>What it looks like</h2><p class="sub">A sample conversation with real numbers from one Etsy search run
on {day} (US shopper). Every dollar figure is what Etsy sellers charge.</p>
<div class="convo">
<div class="u">Top 10 {E(kws)} on Etsy: who sells them, what they charge, and which have a Bestseller badge?</div>
<div class="b"><div class="t">Ran Etsy Search Scraper on “{E(kw)}” (US shopper, {n} listings back)</div>The top 10 on Etsy search right now, with what each seller charges:
<ul>{lis}</ul>Sellers charge {money(min(tp))} to {money(max(tp))} across the top 10. {nb} of 10 have a Bestseller badge and {na} are paid ads.</div>
<div class="u">Do Bestseller listings charge more than the rest?</div>
<div class="b">{a2}</div>
<div class="u">Put it in a report with a price chart</div>
<div class="b">Here's your report: a price chart of all {n} listings, the top shops, Bestseller badges and paid ads, from the rows above.
<div class="t">Ask for a document or PDF if your AI app can make files.</div></div>
</div>
<p class="note">Source: publicrecords Etsy Search Scraper, “{E(kw)}”, {n} listings, {day}.
Answers in your chat will be worded by your AI and use the data from your own run.</p></section>"""
        tryit_file = (f'Download the {n} “{E(kw)}” listings from that run (<a href="{files["ai_sample_csv"]}">CSV</a>) and drop it into any AI chat. Then ask:'
                      f'<ul><li>“What should I charge for {"an" if kw[:1] in "aeiou" else "a"} {E(kw)}?”</li><li>“Which listings have a Bestseller badge, and what do they have in common?”</li>'
                      f'<li>“Write me a one-page report on this niche.”</li></ul>'
                      f'<p class="note" style="margin-bottom:0">The free file is one search from {day}. Connect above for fresh data on any keyword.')

    costs = f"""<section id="cost"><h2>How it works, and what it costs</h2>
<div class="costs">
<div><b>Runs through Apify</b><p>Apify is the platform our tools run on. The link is Apify's MCP server with our two Etsy tools picked. You sign in with your own Apify account: free to create, and the free plan includes $5 of usage a month.</p></div>
<div><b>Pay per result</b><p>Etsy Search: From 8¢ for 1 keyword (top 20 listings). 0.4¢ per listing + 0.005¢ per run, as of Oct 28, 2026 (<a href="https://publicrecords-redirect.publicrecords.workers.dev/r/site-store-search?from=price" rel="noopener">Store pricing</a>). If Etsy blocks a search, you get the most recent cached results, clearly dated, at the same rate; if there's nothing cached, you pay nothing. Apify usage included. On default settings one search returns the top 20 listings in total, even for several keywords; your AI can ask for more at the same rate. To run a search yourself, <a href="https://publicrecords-redirect.publicrecords.workers.dev/r/site-store-tracker?from=price" rel="noopener">open the Etsy Search Scraper in the Apify Console</a>.</p></div>
<div><b>Your account, your results</b><p>Every run and its results stay in your Apify account. Sign-in happens on Apify's own screen; we never see your password. Remove access any time in Apify Console → Settings → API &amp; Integrations.</p></div>
</div></section>"""

    if not tryit_file:
        tryit_file = (f'Download our free top-10 listings file (<a href="{files.get("niche_listings", "data/niche-listings-latest.csv")}">CSV</a>) and drop it into any AI chat. Then ask:'
                      '<ul><li>“Which listings have a Bestseller badge, and what do they have in common?”</li><li>“Write me a one-page report on these niches.”</li></ul>'
                      '<p class="note" style="margin-bottom:0">The free file is one sample run, dated above. Connect above for fresh data on any keyword.')
    tryit = f"""<section><div class="try"><b>No account yet? Try it with our free file.</b> {tryit_file}
Rather not use AI? <a href="{BUILDER}?from=ai">Make a report here</a> or <a href="{RUN_FALLBACK}" rel="noopener">run it inside Apify</a>.</p></div></section>"""

    body = (f"<style>{AI_CSS}</style>{apps}<section><h2>What you can do</h2><p class=\"sub\">Six things to ask once you're connected. "
            f"Copy a prompt, swap in your own niche. Keep the first question small (one keyword, top 5 or 10) so it finishes in about 30 seconds; "
            f"bigger asks take longer.</p><div class=\"uses\">{uses_html}</div></section>{convo}{costs}{tryit}")
    return page("ai.html", f"Ask AI about any Etsy niche: connect Etsy Pulse to {tested_names()} | Etsy Pulse",
                f"Connect our Etsy tools to {tested_names()} through Apify's MCP server. Ask about any Etsy keyword or niche and get answers and reports from fresh public Etsy market data. If Etsy blocks a search, you get the most recent cached results, clearly dated, at the same rate; if there's nothing cached, you pay nothing.",
                body, ctx, hero, scripts=AI_JS)



def tr_niche(r, T):
    return T["movers"].get("niche_names", {}).get(r["category"].split(" > ")[-1].strip(), r["niche"])


def follow_html(T):
    """'Suivre @EtsyPulse' with the verb hidden on narrow phones (like the English 'Follow ')."""
    f = T["follow"]
    return (f'<span class="fw">{E(f[:-len("@EtsyPulse")])}</span>@EtsyPulse' if f.endswith("@EtsyPulse") else E(f))


def tr_home(ctx, P, D):
    return loc_home(ctx, P, D, "tr")


def loc_home(ctx, P, D, lang):
    """/<lang>/index.html: a translated home (tr, fr). Strings from config/i18n/<lang>.json. EXACT-1: numbers are the exact
    counter pairs of the newest Daily Movers day (same as the EN home), window stated; nothing from the scaled 7-day panel.
    LANG-1: builder links from=<lang>-*, Store links ?t=<lang>, beacon p=<lang>-home."""
    T = load_loc(lang)
    L = lang
    lp = LOC_PATH[lang]
    n_tr = lambda x: n_loc(x, lang)
    plus_tr = lambda x: plus_loc(x, lang)
    pct_tr = lambda x, d=0: pct_loc(x, d, lang)
    dec_tr = lambda x, d=1: dec_loc(x, d, lang)
    meta = P["meta"]
    cut, snap = ctx["cut"], ctx["snap"]
    a, b, nz, rz = D["movers"][0], D["movers"][1], D["niches"], D["rising"]
    span = dm_span(D, lang)
    day = date_loc(D["day"], T)
    url = SITE_URL + lp
    og = SITE_URL + "og.png?v=" + cut
    title = T["title"].format(date=day)
    preview_nz = [] if niche_window_held(D, dt.date.fromisoformat(ctx["snap"])) else nz
    desc = T["desc"].format(date=short_date(D["day"], lang, T), shop=a["shop_name"], span=span, gain=plus_tr(a["sales_added"]),
                            niche=loc_niche(preview_nz[0], T) if preview_nz else "", niche_gain=plus_tr(preview_nz[0]["sales_added"]) if preview_nz else "")
    if not preview_nz:
        if lang == "fr":
            desc = desc.replace(";  mène les niches ()", "")
        else:
            desc = desc.replace("; nişlerde  önde ()", "")
    nv = T["nav"]
    nav = loc_nav(lang, ctx, "index.html", T)   # LANG-2: same tabs as the English nav, all inside /<lang>/
    kpis = ('<div class="kpis">'
            f'<div class="kpi"><div class="v">{plus_tr(a["sales_added"])}</div><div class="l">{T["kpi_top"].format(span=span, shop=E(a["shop_name"]))}</div></div>'
            + (f'<div class="kpi"><div class="v">{E(loc_niche(nz[0], T))}</div><div class="l">{T["kpi_niche"].format(span=span, gain=plus_tr(nz[0]["sales_added"]), shops=nz[0]["shops"])}</div></div>' if nz else "")
            + f'<div class="kpi"><div class="v">{plus_tr(sum(x["sales_added"] for x in D["movers"]))}</div><div class="l">{T["kpi_top10"].format(span=span, k=len(D["movers"]))}</div></div>'
            + (f'<div class="kpi"><div class="v">{plus_tr(rz[0]["sales_added"])}</div><div class="l">{T["kpi_rising"].format(shop=E(rz[0]["shop_name"]))}</div></div>' if rz else "")
            + "</div>")
    ins = [T["ins_lead"].format(a=E(a["shop_name"]), span=span, a_gain=plus_tr(a["sales_added"]), b=E(b["shop_name"]),
                                b_gain=plus_tr(b["sales_added"]), x=dec_tr(a["sales_added"] / b["sales_added"]))]
    if nz:
        ins.append(T["ins_niche"].format(niche=E(loc_niche(nz[0], T)), span=span, gain=plus_tr(nz[0]["sales_added"]), shops=nz[0]["shops"],
                                         top=E(nz[0]["top_shop"]), pct=pct_tr(nz[0]["top_shop_added"] / nz[0]["sales_added"])))
    if D["pct"]:
        j = D["pct"][0]
        ins.append(T["ins_jump"].format(shop=E(j["shop_name"]), gain=plus_tr(j["sales_added"]), pct=pct_tr(j["pct_added"] / 100, 1)))
    if rz:
        ins.append(T["ins_small"].format(shop=E(rz[0]["shop_name"]), total=n_tr(rz[0]["sales_total"]), span=span, gain=plus_tr(rz[0]["sales_added"])))
    form = loc_hero_cta(lang, T)
    hero = f"""<div class="hero">{PULSE_SVG}<div class="wrap">
<div class="eyebrow">{E(T['eyebrow'].format(date=day))}</div>
<h1>{E(T['h1'])}</h1>
<p class="lede">{E(T['lede'])}</p>
{form}
<div class="chips"><span>{E(dm_win(D, lang, T))}</span><span>{E(T['growth'])}</span></div>
</div></div>"""
    how = f"""<section id="{T.get('how_id', 'how')}"><h2>{T['how_h2']}</h2><p class="sub">{T['how_sub']}</p><div class="howtr">
<ol><li><b>{T['how_1_t']}</b><p>{T['how_1_p']}</p></li><li><b>{T['how_2_t']}</b><p>{T['how_2_p']}</p></li><li><b>{T['how_3_t']}</b><p>{T['how_3_p']}</p></li></ol>
<p class="note">{T['how_note']}</p>
<p><a class="btn" href="{loc_builder(L)}?from={L}-how">{T['how_btn']}</a></p>
<p class="note">{T['how_store']} <a href="{R}site-store-search?t={L}">Etsy Search Scraper</a> · <a href="{R}site-store-tracker?t={L}">Open in Apify Console</a></p>
<p class="note">{T['how_ai']} <a href="/{lp}ai.html?from={L}-how-ai">{T['how_ai_link']}</a></p>
</div></section>"""
    rl = "".join(f'<a href="/{lp}{h}">{E(t)}</a>' for h, t in T["reports"].items() if h in ctx["pages"])
    cta_ = loc_cta(ctx, lang, T)
    body = f"""{kpis}
<section>{insights_block(ins, T['takeaways'])}</section>
<section><div class="dmwin">{E(dm_win(D, lang, T))}</div><h2>{T['top10_h2']}</h2><p class="sub">{T['top10_sub']}</p>
{dm_rows(D["movers"], "sales_added", lang, T)}</section>
{how}
<section><h2>{T['reports_h2']}</h2><div class="rlinks">{rl}</div></section>
{cta_}"""
    return f"""<!doctype html>
<html lang="{lang}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{url}">
{hreflang_links("home")}{lang_redirect_js(lang, "home")}
<meta name="theme-color" content="{ORANGE}">
<link rel="icon" href="/assets/favicon.ico" sizes="any"><link rel="icon" type="image/png" sizes="32x32" href="/assets/favicon-32.png">
<link rel="apple-touch-icon" href="/assets/apple-touch-icon.png">
<meta property="og:type" content="website"><meta property="og:site_name" content="Etsy Pulse"><meta property="og:locale" content="{T['og_locale']}">
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{og}">
<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:site" content="@EtsyPulse">
<meta name="twitter:title" content="{E(title)}"><meta name="twitter:description" content="{E(desc)}">
<meta name="twitter:image" content="{og}">
<style>{CSS}{DM_CSS}</style>
<link rel="stylesheet" href="/assets/builder.css?v={cut}-b1">
</head><body>
<header class="top"><div class="wrap"><a class="brand" href="/{lp}"><img src="/assets/logo-96.png" alt="" width="30" height="30">Etsy Pulse</a>
<a class="x" href="{X_URL}" rel="noopener">{follow_html(T)}</a>{lang_menu(lang, "home")}</div></header>
<nav class="tabs" aria-label="{E(nv.get('aria', 'Reports'))}"><div class="wrap">{nav}</div></nav>
{hero}
<main class="wrap">
{body}
</main>
<footer><div class="wrap">
<p>{T['footer_1']}</p>
{track_shop_footer_p(lang, T)}
<p>{E(T['footer_2'].format(cut=day, snap=day))}</p>
</div></footer>
{LANG_JS}
{view_js(lang + "-home")}
</body></html>
"""


# ---------------------------------------------------------------- LANG-2 (Mark t627u): every public page in fr and tr
# /fr/ and /tr/ mirror the English site page for page: home, ai.html, run.html (report builder, assets/builder.js reads
# its UI strings from config/i18n/<lang>.json "builder"), rising.html, niche.html, movers/ and every dated movers/<day>/.
# Strings live in config/i18n/<lang>.json "pg"; every number comes from the same data as the English page, formatted for
# the language. Builder links stay inside the language (/fr/run.html?…&from=fr-…), Store links carry ?t=<lang>.
LOC_NAV = [("index.html", "home"), ("ai.html", "ai"), ("movers/", "movers"), ("movers/#niches", "niches"),
           ("run.html", "run"), ("rising.html", "rising"), ("niche.html", "niche"), ("compare.html", "compare")]
AI_CLIENT_RX = re.compile(r"\bclaude\b|chatgpt|\bgemini\b|copilot|\bcursor\b|perplexity|openai", re.I)


def loc_nav(lang, ctx, active, T):
    """Same tabs in the same order as the English nav (NAV-1), labels from <lang>.json, every link inside /<lang>/."""
    lp, nv, M = LOC_PATH[lang], T["nav"], T["movers"]
    lab = {"home": nv["home"], "ai": nv["ai"], "movers": M["nav"], "niches": M["nav_niches"], "run": nv["run"],
           "rising": nv["rising"], "niche": nv["niche"], "compare": nv["compare"]}
    out = []
    for h, k in LOC_NAV:
        if not (h in ctx["pages"] or (h == "movers/#niches" and "movers/" in ctx["pages"] and dm_has_niches())):
            continue
        href = "/" + lp + ("" if h == "index.html" else h) + (f"?from={lang}-nav" if h == BUILDER else "")
        out.append(f'<a href="{href}"{" class=on" if h == active else ""}>{lab[k]}</a>')
    return "".join(out)


def loc_builder(lang):
    return "/" + LOC_PATH[lang] + BUILDER


def loc_link(link, lang):
    """An English builder link (run.html?…&from=site-…) as the same link on the language's builder, from=<lang>-…"""
    if link.startswith(BUILDER):
        return "/" + LOC_PATH[lang] + re.sub(r"(^|[?&;])from=", lambda m: f"{m.group(1)}from={lang}-", link)
    return link


def money_loc(v, lang, d=2):
    if v is None:
        return "—"
    s_ = f"{v:,.{d}f}"
    if lang == "fr":
        return s_.replace(",", "\u00a0").replace(".", ",") + "\u00a0$"
    if lang == "tr":
        return "$" + s_.replace(",", "#").replace(".", ",").replace("#", ".")
    return "$" + s_


def band_loc(lbl, lang, P):
    """'under $15' / '$15–30' / '$60+' (niche CSV band names) in the page language."""
    m = re.match(r"under \$(\d+)$", lbl)
    if m:
        return P["band_under"].format(p=money_loc(int(m.group(1)), lang, 0))
    m = re.match(r"\$(\d+)\+$", lbl)
    if m:
        return P["band_plus"].format(p=money_loc(int(m.group(1)), lang, 0))
    m = re.match(r"\$(\d+)[–-](\d+)$", lbl)
    if m:
        a_, b_ = m.groups()
        return f"{a_}–{b_}\u00a0$" if lang == "fr" else f"${a_}–{b_}"
    return lbl


def loc_cta(ctx, lang, T):
    lb = loc_builder(lang)
    return f"""<section class="cta">
<h2>{T['cta_h2']}</h2>
<p>{T['cta_p']}</p>
<a class="btn" href="{lb}?type=niche&amp;from={lang}-cta">{T['cta_niche']}</a><a class="btn ghost" href="{lb}?type=rivals&amp;from={lang}-cta">{T['cta_rivals']}</a>
<div class="disc">{T['price_line']}</div>
</section>"""


def loc_hero_cta(lang, T, src="hero"):
    return (f'<form class="qform" action="{loc_builder(lang)}" method="get" role="search">'
            f'<input name="q" type="search" placeholder="{E(T["form_placeholder"])}" aria-label="{E(T["form_aria"])}" enterkeyhint="go" autocomplete="off">'
            f'<input type="hidden" name="from" value="{lang}-{src}"><button type="submit">{E(T["form_button"])}</button></form>'
            f'<div class="qsub">{E(T["form_sub"])} <a href="{RUN_FALLBACK}?t={lang}" rel="noopener">{E(T["form_fallback"])}</a></div>')


def loc_report_btn(slug, actor_label, text, lang, T):
    P = T["pg"]["common"]
    return (f'<div class="rbtn"><span>{text}</span>'
            f'<a href="{loc_builder(lang)}?type={REPORT_TYPE.get(slug, "niche")}&amp;from={lang}-{slug}">{P["run_yourself"]}</a></div>'
            f'<p class="note" style="margin-top:6px">{P["report_btn_note"].format(actor=actor_label)}</p>')


def loc_more50(link, what, ready, src, lang, T):
    P = T["pg"]["common"]
    if ready:
        return (f'<div class="rbtn more50"><span>{P["more50_ready"].format(c=CUSTOM_N, what=what, p=PUBLIC_N)}</span>'
                f'<a href="{loc_link(link, lang)}">{P["more50_btn"]}</a></div>')
    return (f'<div class="rbtn more50"><span>{P["more50_wait"].format(c=CUSTOM_N, p=PUBLIC_N)}</span>'
            f'<a href="{loc_link(niche_link(src=src + "-top50-niche"), lang)}">{P["more50_wait_btn"]}</a></div>')


def loc_fresh_box(snapshot_label, rows_label, lang, T, kind="panel"):
    P = T["pg"]["common"]
    cad = cadence_word(kind)
    cw = P["cad_daily"] if cad == "daily" else P["cad_weekly"] if cad == "weekly" else P["cad_n"].format(n=re.sub(r"\D", "", cad))
    line = (P["fresh_niche"] if kind == "niche" else P["fresh_panel_daily"] if cad == "daily" else P["fresh_panel"]).format(cad=cw)
    return (f'<div class="fresh"><div><b>{line}</b> {P["fresh_q"]} '
            f'<a href="{loc_builder(lang)}?from={lang}-fresh">{P["fresh_btn"]}</a></div>'
            f'<div class="snap">{P["snap"].format(label="<b>" + E(snapshot_label) + "</b>", rows="<b>" + E(rows_label) + "</b>", cad=cw)}</div></div>')


def loc_simple_hero(lang, T, eyebrow, h1, lede, win, cta_=True):
    return (f'<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:30px"><div class="eyebrow">{eyebrow}</div>'
            f'<h1>{h1}</h1><p class="lede">{lede}</p>{loc_hero_cta(lang, T) if cta_ else ""}'
            + (f'<div class="chips"><span>{E(win)}</span></div>' if win else "") + '</div></div>')


ROOT_ASSET_RX = re.compile(r'((?:href|src|poster|action)=")((?:assets|data)/)')


def loc_page(lang, rel, title, desc, body, ctx, T, hero="", scripts="", with_cta=True, pg=None, footer_date=None):
    """Shell of one translated page (same layout as page()): /<lang>/<rel>. Assets and data are root-absolute."""
    lp = LOC_PATH[lang]
    url = SITE_URL + lp + rel
    og = SITE_URL + "og.png?v=" + ctx["cut"]
    pg = pg or (re.sub(r"\.html$", "", rel) or "home")
    out = f"""<!doctype html>
<html lang="{lang}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{url}">
{hreflang_links(rel)}{lang_redirect_js(lang, rel)}
<meta name="theme-color" content="{ORANGE}">
<link rel="icon" href="/assets/favicon.ico" sizes="any"><link rel="icon" type="image/png" sizes="32x32" href="/assets/favicon-32.png">
<link rel="apple-touch-icon" href="/assets/apple-touch-icon.png">
<meta property="og:type" content="website"><meta property="og:site_name" content="Etsy Pulse"><meta property="og:locale" content="{T['og_locale']}">
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{og}">
<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:site" content="@EtsyPulse">
<meta name="twitter:title" content="{E(title)}"><meta name="twitter:description" content="{E(desc)}">
<meta name="twitter:image" content="{og}">
<style>{CSS}{DM_CSS}</style>
<link rel="stylesheet" href="/assets/builder.css?v={ctx['cut']}-b1">
</head><body>
<header class="top"><div class="wrap"><a class="brand" href="/{lp}"><img src="/assets/logo-96.png" alt="" width="30" height="30">Etsy Pulse</a>
<a class="x" href="{X_URL}" rel="noopener">{follow_html(T)}</a>{lang_menu(lang, rel)}</div></header>
<nav class="tabs" aria-label="{E(T['nav'].get('aria', 'Reports'))}"><div class="wrap">{loc_nav(lang, ctx, rel or "index.html", T)}</div></nav>
{hero or ""}
<main class="wrap">
{body}
{loc_cta(ctx, lang, T) if with_cta else ""}
</main>
<footer><div class="wrap">
<p>{T['footer_1']}</p>
{track_shop_footer_p(lang, T)}
<p>{E(T['footer_2'].format(cut=date_loc(footer_date if footer_date is not None else ctx['snap'], T), snap=date_loc(footer_date if footer_date is not None else ctx['snap'], T)))}</p>
</div></footer>
{LANG_JS}
{view_js(f"{lang}-{pg}")}
{scripts}
</body></html>
"""
    return ROOT_ASSET_RX.sub(r"\1/\2", out)


def loc_rising(ctx, D, files, CL, lang):
    T = load_loc(lang)
    P, M = T["pg"]["rising"], T["movers"]
    rz = D["rising"]
    span, sd_, win = dm_span(D, lang), short_date(D["day"], lang, T), dm_win(D, lang, T)
    ri = [P["ins"].format(shop=E(rz[0]["shop_name"]), total=n_loc(rz[0]["sales_total"], lang), gain=plus_loc(rz[0]["sales_added"], lang),
                          span=span, pct=pct_loc(rz[0]["pct_added"] / 100, 1, lang))]
    method = (M.get("method_1") if int(D["meta"]["window_days"]) == 1 and M.get("method_1") else M["method"]).format(n=int(D["meta"]["window_days"]))
    body = f"""{loc_fresh_box(date_loc(D['day'], T), P["rows_label"].format(k=len(rz)), lang, T)}<section>{insights_block(ri, T["pg"]["common"]["insights_title"])}{loc_report_btn("site-rising", "Etsy Shop Sales Tracker", P["btn"], lang, T)}</section>
<section><div class="dmwin">{E(win)}</div><h2>{P["h2"]}</h2><p class="sub">{P["sub"]}</p>
{dm_rows(rz, "sales_added", lang, T)}
{loc_more50(CL["rising"]["url"], P["more_what"], CL["rising"]["ready"], f"{lang}-site-rising", lang, T)}
{dl("/" + files['rising'], P["dl"].format(k=len(rz), day=D["day"]))}<p class="note">{E(method)}</p></section>"""
    return loc_page(lang, "rising.html", P["title"].format(date=sd_),
                    P["desc"].format(span=span, shop=rz[0]["shop_name"], gain=plus_loc(rz[0]["sales_added"], lang)),
                    body, ctx, T, loc_simple_hero(lang, T, P["eyebrow"], P["h1"], P["lede"], win),
                    footer_date=D["day"])


def loc_niche_insights(N, lang, T):
    P = T["pg"]["niche"]
    rows = [r for r in N["rows"] if (r.get("listings") or 0) >= 20]
    out = []
    if not rows:
        return out
    for r in rows[:3]:
        bands = {k[5:]: v for k, v in r.items() if k.startswith("band ")}
        bk, bv = max(bands.items(), key=lambda kv: kv[1] or 0)
        out.append(P["ins_price"].format(kw=E(r["keyword"]), m=money_loc(r["price_median"], lang), a=money_loc(r["price_p25"], lang),
                                         b=money_loc(r["price_p75"], lang), band=E(band_loc(bk, lang, P)), v=int(bv), k=int(r["listings"])))
    hi = max(rows, key=lambda r: r["bestseller_share"])
    lo = min(rows, key=lambda r: r["bestseller_share"])
    if hi is not lo:
        out.append(P["ins_badge"].format(a=pct_loc(hi["bestseller_share"], 0, lang), hi=E(hi["keyword"]), b=pct_loc(lo["bestseller_share"], 0, lang), lo=E(lo["keyword"])))
    fs = max(rows, key=lambda r: r["free_shipping_share"])
    out.append(P["ins_free"].format(kw=E(fs["keyword"]), p=pct_loc(fs["free_shipping_share"], 0, lang)))
    return out


def loc_niche_page(ctx, N, files, lang):
    T = load_loc(lang)
    P = T["pg"]["niche"]
    nr = [x for x in N["rows"] if (x.get("listings") or 0) >= 20]
    nd = date_loc(N["cut"], T)
    cards = []
    for x in nr:
        bands = [(k[5:], int(v or 0)) for k, v in x.items() if k.startswith("band ")]
        tot = sum(v for _, v in bands) or 1
        segs = "".join(f'<i style="width:{100 * v / tot:.1f}%;background:{BAND_COLORS[i]}">{v if v / tot > .08 else ""}</i>'
                       for i, (_, v) in enumerate(bands) if v)
        leg = "".join(f'<span><i style="background:{BAND_COLORS[i]}"></i>{E(band_loc(lbl, lang, P))}</span>' for i, (lbl, _) in enumerate(bands))
        frm = cat_loc(x["from_category"], T) if x["from_category"] else P["hot"]
        cards.append(f"""<div class="nc"><h3>“{E(x['keyword'])}”</h3>
<div class="from">{E(P["card_from"].format(cat=frm, k=int(x['listings'])))}{E(P["card_etsy"].format(n=n_loc(x['etsy_total_results'], lang))) if x.get('etsy_total_results') else ''}</div>
<div class="stats"><div><b>{money_loc(x['price_median'], lang)}</b><span>{P["typical"]}</span></div>
<div><b>{money_loc(x['price_p25'], lang)}–{money_loc(x['price_p75'], lang)}</b><span>{P["most"]}</span></div>
<div><b>{pct_loc(x['bestseller_share'], 0, lang)}</b><span>{P["best"]}</span></div></div>
<div class="bands">{segs}</div><div class="legend">{leg}</div>
<div class="facts"><span>{P["free"]} <b>{pct_loc(x['free_shipping_share'], 0, lang)}</b></span><span>{P["reviews"]} <b>{n_loc(x['median_shop_reviews'] or 0, lang)}</b></span></div>
<a class="more" href="{loc_link(niche_link(x['keyword'], 'site-niche-top50'), lang)}">{P["card_more"].format(c=CUSTOM_N, kw=E(x['keyword']))}</a></div>""")
    kws = [k["keyword"] for k in N["meta"]["keywords"]]
    missing = [k for k in kws if k not in [x["keyword"] for x in nr]]
    miss_note = P["miss"].format(kws=", ".join(missing)) if missing else ""
    extra = (" + " + ", ".join(N["meta"].get("extra_run_ids", []))) if N["meta"].get("extra_run_ids") else ""
    at = (N["meta"].get("captured_at") or "")[:16].replace("T", " ")
    body = f"""{loc_fresh_box(date_loc((N['meta'].get('captured_at') or N['cut'])[:10], T), P["rows_label"].format(listings=n_loc(N['meta']['rows']['listings'], lang), k=len(nr)), lang, T, "niche")}<section>{insights_block(loc_niche_insights(N, lang, T), T["pg"]["common"]["insights_title"])}{loc_report_btn("site-niche", "Etsy Search Scraper", P["btn"], lang, T)}</section>
<section><h2>{P["h2"]}</h2><p class="sub">{P["sub"].format(date=nd)}</p>
<div class="niche">{''.join(cards)}</div>
{loc_more50(niche_link(src="site-niche-top50-any"), P["more_what"], True, f"{lang}-site-niche", lang, T)}
{dl("/" + files['niche_summary'], P["dl_summary"].format(k=len(N['rows'])))} {dl("/" + files['niche_listings'], P["dl_listings"].format(p=PUBLIC_N, r=files['niche_listings_rows']))}
<p class="note">{E(P["source"].format(run=N['meta']['run_id'], extra=extra, at=at, n=n_loc(N['meta']['rows']['listings'], lang), miss=miss_note))}</p></section>"""
    return loc_page(lang, "niche.html", P["title"].format(kws=", ".join(x["keyword"] for x in nr)), P["desc"].format(date=nd),
                    body, ctx, T, loc_simple_hero(lang, T, P["eyebrow"], P["h1"], P["lede"].format(date=nd), dm_win(dm_load(dm_days()[-1]), lang, T)))


def builder_i18n(lang):
    """window.EP_I18N for assets/builder.js on /<lang>/run.html. Fails the build if a T("…") string has no translation."""
    T = load_loc(lang)
    B = T.get("builder") or {}
    src = open(os.path.join(ROOT, "assets", "builder.js"), encoding="utf-8").read()
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    keys = []
    for m in re.finditer(r'\bT\("((?:[^"\\]|\\.)*)"', src):
        k = json.loads('"' + m.group(1).replace("\\'", "'") + '"')
        if k not in keys:
            keys.append(k)
    miss = [k for k in keys if k not in B]
    phb = [k for k in keys if k in B and sorted(set(re.findall(r"\{\w+\}", k))) != sorted(set(re.findall(r"\{\w+\}", B[k])))]
    if miss or phb:
        raise SystemExit(f"builder i18n ({lang}): {len(miss)} untranslated builder.js strings, {len(phb)} with wrong placeholders:\n  "
                         + "\n  ".join([f"missing: {k[:90]}" for k in miss] + [f"placeholders: {k[:90]}" for k in phb])
                         + f"\n  (add them to config/i18n/{lang}.json \"builder\")")
    locale = {"fr": "fr-CA", "tr": "tr-TR"}[lang]
    data = {"lang": lang, "locale": locale, "s": {k: B[k] for k in keys}}
    return "<script>window.EP_I18N=" + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ";</script>"


def loc_run(ctx, lang):
    T = load_loc(lang)
    P = T["pg"]["run"]
    hero = (f'<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:52px"><div class="eyebrow">{P["eyebrow"]}</div>'
            f'<h1>{P["h1"]}</h1><p class="lede">{P["lede"]}</p></div></div>')
    body = f"""<div id="builder" class="bld"><noscript><div class="berr">{P["noscript"]}
<a href="{R}site-store-search?t={lang}">Etsy Search Scraper</a> · <a href="{R}site-store-tracker?t={lang}">Open in Apify Console</a>.</div></noscript></div>
<div id="progress" hidden></div>
<div id="report" hidden></div>
<section class="how-sec"><h2>{P["how_h2"]}</h2><p class="sub">{P["how_sub"]}</p>
<div class="how">
<div><b>{P["s1_t"]}</b><p>{P["s1_p"]}</p></div>
<div><b>{P["s2_t"]}</b><p>{P["s2_p"]}</p></div>
<div><b>{P["s3_t"]}</b><p>{P["s3_p"]}</p></div>
</div>
<p class="note">{P["note"]}</p></section>"""
    return loc_page(lang, BUILDER, P["title"], P["desc"], body, ctx, T, hero, with_cta=False,
                    scripts=builder_i18n(lang) + f'<script src="/assets/builder.js?v={ctx["cut"]}-b8" defer></script>')



# ---------------------------------------------------------------- COMPARE-1: /compare.html (Mark t645u/t646u)
# "Your product vs the market": explains the comparison card (assets/compare/product-sample.png, a real listing rendered
# by x-etsypulse/facebook/shop-vs-market/make_product_vs_market_card.py) and opens the existing builder already set up:
# step 1 = niche report on the visitor's keywords with f-mine (their shop/listing links, kept in the browser) so the report
# shows a "Your product vs the market" section; step 2 = their shop's sales pace (Shop Sales Tracker, velocity/rivals).
# The short URL on the cards is www.etsypulse.ca/compare (GitHub Pages serves compare.html for /compare).
COMPARE = "compare.html"
COMPARE_EN = {
    "title": "Your Etsy product vs the market: price, search spot, badges, reviews, sales pace | Etsy Pulse",
    "desc": "Compare one of your Etsy listings with the search buyers use: what it charges vs what other sellers charge, its search position, free shipping, badges, reviews and your shop's sales pace. Live, on your own Apify account.",
    "eyebrow": "Etsy Pulse · Product vs the market",
    "h1": "Your product vs the market",
    "lede": "Pick one of your listings and see where it stands in the search buyers actually use. Then run the same comparison on your full product suite, here, on live data.",
    "show_h2": "What the comparison shows",
    "show_sub": "Every row comes from a live run. A row we can't fill from real data is left off, never guessed.",
    "rows": [["What it charges", "Where your price sits among what other sellers charge in the same search."],
             ["Search position", "Where your listing shows for the keyword, and whether that spot is an ad."],
             ["Free shipping", "Yours vs the share of results that offer it."],
             ["Badges", "Bestseller and Popular now on your listing vs the top 10 results."],
             ["Reviews", "The rating and review count on your search card vs the top 10."],
             ["Shop sales pace", "Sales your shop added vs the top shops you name, from public shop sales counters."]],
    "img_alt": "Example card: one apron listing compared with the US Etsy search for aprons",
    "img_cap": "Example: one real apron listing against the US Etsy search for “aprons”, Oct 7.",
    "form_h2": "Run it on your products",
    "form_sub": "Two short runs on your own Apify account. Nothing to install, no code.",
    "f_shop": "Your shop name or link", "f_shop_ph": "YourShopName",
    "f_kw": "Keywords buyers use for your products <em>(one per line)</em>", "f_kw_ph": "aprons\npersonalized apron",
    "f_links": "Listing links to highlight <em>(optional, one per line)</em>",
    "f_links_hint": "Leave empty to highlight every listing from your shop that shows up.",
    "f_rivals": "Shops to compare with <em>(optional, one per line)</em>", "f_rivals_ph": "TopShopInYourNiche",
    "go1": "1 · Run the market comparison →",
    "go1_note": "Our Etsy Search tool reads the search for each keyword. Your listings get their own “vs the market” section in the report.",
    "go2": "2 · Run your shop's sales pace →",
    "go2_note": "Our Etsy Shop Sales Tracker. A shop we don't read yet returns nothing this time and is added for the next daily read; you pay only for rows returned.",
    "need": "Add your shop name and at least one keyword first.",
    "ai": "Prefer to ask in your AI chat? <a href=\"{ai}\">Connect Etsy Pulse to your AI chat</a> and ask “how does my listing compare?”.",
}
COMPARE_CSS = """<style>.cmp2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:24px;align-items:start}
.cmp2 img{width:100%;height:auto;border-radius:16px;border:1px solid #ececee;box-shadow:0 6px 24px rgba(0,0,0,.06)}
.cmp2 figcaption{color:#71717a;font-size:14px;margin-top:6px}.cmprows{list-style:none;padding:0;margin:0}
.cmprows li{background:#fff;border:1px solid #ececee;border-radius:12px;padding:12px 14px;margin-bottom:10px}
.cmprows b{display:block;color:#FD5E02}.cmpf{background:#fff;border:1px solid #ececee;border-radius:16px;padding:18px}
.cmpf label{display:block;font-weight:700;margin:12px 0 6px}.cmpf input,.cmpf textarea{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #d4d4d8;border-radius:10px;font:inherit}
.cmpf .hint{color:#71717a;font-size:14px;margin:4px 0 0}.cmpgo{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:16px}
.cmpgo a{display:block;background:#FD5E02;color:#fff;font-weight:800;padding:13px 16px;border-radius:12px;text-align:center}
.cmpgo a.alt{background:#17171a}.cmpgo a[aria-disabled=true]{opacity:.45;pointer-events:none}.cmpgo p{color:#71717a;font-size:14px;margin:6px 0 0}
@media(max-width:760px){.cmp2,.cmpgo{grid-template-columns:1fr}}</style>"""
# the link builder: same parameters the site's own "Run this report yourself" links use (niche_link / custom report)
COMPARE_JS = """<script>(function(){var f=document.getElementById('cmpf');if(!f)return;var B=f.getAttribute('data-builder'),src=f.getAttribute('data-from');
function L(id){return (document.getElementById(id).value||'').split(/[\\n,]+/).map(function(s){return s.trim()}).filter(Boolean)}
function sn(s){s=s.trim().replace(/^@/,'');var m=s.match(/etsy\\.com\\/(?:[a-z-]+\\/)?shop\\/([A-Za-z0-9_-]+)/i);if(m)return m[1];m=s.match(/^https?:\\/\\/([A-Za-z0-9-]+)\\.etsy\\.com/i);if(m&&m[1].toLowerCase()!=='www')return m[1];return s.replace(/[^A-Za-z0-9_-]/g,'')}
function upd(){var shop=sn(L('c-shop')[0]||''),kw=L('c-kw'),links=L('c-links'),riv=L('c-rivals').map(sn).filter(Boolean);
var p=new URLSearchParams();p.set('type',kw.length>1?'compare':'niche');if(kw.length)p.set('q',kw.join('\\n'));
var mine=links.length?links:(shop?[shop]:[]);if(mine.length)p.set('f-mine',mine.join('\\n'));
p.set('f-perkw','50');p.set('f-sort','relevance');p.set('f-region','US');p.set('f-fill','1');p.set('from',src);
var a1=document.getElementById('c-go1'),a2=document.getElementById('c-go2');a1.href=B+'?'+p.toString();
var q=new URLSearchParams();var shops=(shop?[shop]:[]).concat(riv);q.set('type',shops.length>1?'rivals':'velocity');if(shops.length)q.set('shops',shops.join(','));q.set('from',src+'-pace');a2.href=B+'?'+q.toString();
a1.setAttribute('aria-disabled',kw.length&&(shop||links.length)?'false':'true');a2.setAttribute('aria-disabled',shop?'false':'true');
document.getElementById('c-need').hidden=!!(kw.length&&shop)}
f.addEventListener('input',upd);upd()})();</script>"""


def compare_body(S, builder, src, ai_href, img):
    rows = "".join(f"<li><b>{E(t)}</b>{E(d)}</li>" for t, d in S["rows"])
    return f"""{COMPARE_CSS}<section><h2>{S["show_h2"]}</h2><p class="sub">{S["show_sub"]}</p>
<div class="cmp2"><figure style="margin:0"><img src="{img}" width="1200" height="1200" loading="lazy" alt="{E(S["img_alt"])}"><figcaption>{S["img_cap"]}</figcaption></figure>
<ul class="cmprows">{rows}</ul></div></section>
<section id="run"><h2>{S["form_h2"]}</h2><p class="sub">{S["form_sub"]}</p>
<form class="cmpf" id="cmpf" data-builder="{builder}" data-from="{src}" onsubmit="return false">
<label for="c-shop">{S["f_shop"]}</label><input id="c-shop" type="text" autocomplete="off" placeholder="{E(S["f_shop_ph"])}">
<label for="c-kw">{S["f_kw"]}</label><textarea id="c-kw" rows="2" placeholder="{E(S["f_kw_ph"])}"></textarea>
<label for="c-links">{S["f_links"]}</label><textarea id="c-links" rows="2" placeholder="https://www.etsy.com/listing/1234567890"></textarea><p class="hint">{S["f_links_hint"]}</p>
<label for="c-rivals">{S["f_rivals"]}</label><textarea id="c-rivals" rows="2" placeholder="{E(S["f_rivals_ph"])}"></textarea>
<p class="hint" id="c-need">{S["need"]}</p>
<div class="cmpgo"><div><a id="c-go1" href="{builder}?type=niche&amp;from={src}" aria-disabled="true">{S["go1"]}</a><p>{S["go1_note"]}</p></div>
<div><a class="alt" id="c-go2" href="{builder}?type=velocity&amp;from={src}-pace" aria-disabled="true">{S["go2"]}</a><p>{S["go2_note"]}</p></div></div>
</form><p class="note">{S["ai"].format(ai=ai_href)}</p></section>"""


def compare_hero(S):
    return (f'<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:40px"><div class="eyebrow">{S["eyebrow"]}</div>'
            f'<h1>{S["h1"]}</h1><p class="lede">{S["lede"]}</p></div></div>')


def compare_page(ctx):
    S = COMPARE_EN
    return page(COMPARE, S["title"], S["desc"], compare_body(S, BUILDER, "compare", "ai.html#connect", "assets/compare/product-sample.png"),
                ctx, compare_hero(S), scripts=COMPARE_JS)


def loc_compare(ctx, lang):
    T = load_loc(lang)
    S = T["pg"]["compare"]
    miss = [k for k in COMPARE_EN if k not in S]
    if miss:
        raise SystemExit(f"compare page ({lang}): missing keys {miss} in config/i18n/{lang}.json pg.compare")
    lp = LOC_PATH[lang]
    return loc_page(lang, COMPARE, S["title"], S["desc"],
                    compare_body(S, "/" + lp + BUILDER, f"{lang}-compare", "/" + lp + "ai.html#connect", "/assets/compare/product-sample.png"),
                    ctx, T, compare_hero(S), scripts=COMPARE_JS, pg="compare")


def loc_ai(ctx, files, lang):
    """/<lang>/ai.html. Taglines, title, meta and hero stay generic ('votre chat IA' / 'yapay zekâ sohbeti'); a client is
    named only inside its tested connect card (AI-PAGE-2: TESTED_CLIENTS), because those steps are factual instructions."""
    T = load_loc(lang)
    P = T["pg"]["ai"]
    copy = lambda label=P["copy_link"]: f'<button class="abtn" type="button" data-copy="{E(MCP_URL)}">{label}</button>'
    hero = f"""<div class="hero aih">{PULSE_SVG}<div class="wrap" style="padding-bottom:40px">
<div><div class="eyebrow">{P["eyebrow"]}</div>
<h1>{P["h1"]}</h1>
<p class="lede">{P["lede"]}</p>
<ol class="steps3"><li>{P["step1"]}</li><li>{P["step2"]}</li><li>{P["step3"]}</li></ol>
<div class="hcta"><a class="hbtn" href="#connect">{P["hero_btn"]}</a><small>{P["hero_price"]}</small></div></div>
<div><video autoplay muted loop playsinline preload="metadata" poster="assets/ai/etsypulse-ai-wide-poster.png" width="1200" height="676"
aria-label="{E(P["video_aria"])}">
<source src="assets/ai/etsypulse-ai-wide.webm" type="video/webm"><source src="assets/ai/etsypulse-ai-wide.mp4" type="video/mp4">
<img class="poster" src="assets/ai/etsypulse-ai-wide-poster.png" alt="{E(P["video_alt"])}"></video></div>
</div></div>"""
    C = P["cards"]
    untranslated = [k for k in TESTED_CLIENTS if k not in C]
    if untranslated:
        raise SystemExit(f"ai page ({lang}): connect card for tested client(s) {untranslated} missing in config/i18n/{lang}.json pg.ai.cards")
    cards = {"claude": f"""<div class="app"><h3>Claude</h3><p>{C["claude"]["p"]}</p>
<div class="acts">{copy(C["claude"]["copy"])}<a class="abtn ghost" href="{E(CLAUDE_ADD_LINK)}" target="_blank" rel="noopener">{C["claude"]["open"]}</a></div>
<ol>{"".join(f"<li>{x}</li>" for x in C["claude"]["steps"])}</ol></div>"""}
    cards_html = "\n".join(cards[k] for k in TESTED_CLIENTS if k in cards)
    apps = f"""<section id="connect"><h2>{P["connect_h2"]}</h2>
<p class="sub">{P["connect_sub"]}</p>
<div class="urlbox"><code>{E(MCP_URL)}</code>{copy()}</div>
<div class="apps" style="margin-top:14px">
{cards_html}
</div>
<p class="note">{P["other_app"].format(link=f'<a href="{E(MCP_SETUP_LINK)}" target="_blank" rel="noopener">{P["other_app_link"]}</a>')}</p></section>"""
    uses_html = "".join(f'<div class="use"><h3>{E(u["t"])}</h3><p>{E(u["d"])}</p><q>{E(u["p"])}</q><div class="f">{E(u["f"])}</div></div>' for u in P["uses"])
    S = files.get("ai_sample")
    convo, tryit_file = "", ""
    mo = lambda v: money_loc(v, lang)
    if S:
        Ms, Rs = S["meta"], S["rows"]
        kw = Ms["queries"][0]
        n_ = len(Rs)
        top = Rs[:10]
        when = dt.datetime.fromisoformat(Ms["finished_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/Toronto"))
        day = date_loc(when.date().isoformat(), T)

        def tags(r):
            t = [x for x, on in ((P["tag_best"], r["bestseller"]), (P["tag_ad"], r["is_ad"])) if on]
            return f" ({', '.join(t)})" if t else ""
        lis = "".join(f"<li>{r['position']}. {E(r['shop_name'])} <b>{mo(r['price'])}</b>{tags(r)}</li>" for r in top)
        tp = [r["price"] for r in top]
        nb = sum(r["bestseller"] for r in top)
        na = sum(r["is_ad"] for r in top)
        B = [r["price"] for r in Rs if r["bestseller"]]
        O = [r["price"] for r in Rs if not r["bestseller"]]
        if B and O:
            from decimal import Decimal, ROUND_HALF_UP
            avg = lambda xs: float((sum(Decimal(repr(x)) for x in xs) / len(xs)).quantize(Decimal("0.01"), ROUND_HALF_UP))
            ab, ao = avg(B), avg(O)
            a2 = (P["a2"].format(lead=P["a2_yes"] if ab > ao else P["a2_no"], nb=len(B), n=n_)
                  + f"<ul><li>{P['a2_best'].format(avg=f'<b>{mo(ab)}</b>', lo=mo(min(B)), hi=mo(max(B)))}</li>"
                  f"<li>{P['a2_rest'].format(avg=f'<b>{mo(ao)}</b>', lo=mo(min(O)), hi=mo(max(O)))}</li></ul>"
                  f'<div class="t">{P["a2_small"].format(nb=len(B), no=len(O))}</div>')
        else:
            a2 = P["a2_all" if B else "a2_none"].format(n=n_)
        convo = f"""<section><h2>{P["convo_h2"]}</h2><p class="sub">{P["convo_sub"].format(day=day)}</p>
<div class="convo">
<div class="u">{P["q1"].format(kw=E(kw))}</div>
<div class="b"><div class="t">{P["ran"].format(kw=E(kw), n=n_)}</div>{P["a1_lead"]}
<ul>{lis}</ul>{P["a1_sum"].format(lo=mo(min(tp)), hi=mo(max(tp)), nb=nb, na=na)}</div>
<div class="u">{P["q2"]}</div>
<div class="b">{a2}</div>
<div class="u">{P["q3"]}</div>
<div class="b">{P["a3"].format(n=n_)}
<div class="t">{P["a3_note"]}</div></div>
</div>
<p class="note">{P["convo_src"].format(run=E(Ms['run_id']), build=E(Ms['build_number']), kw=E(kw), n=n_, day=day)}</p></section>"""
        tryit_file = P["try_file"].format(n=n_, kw=E(kw), csv=f'<a href="/{files["ai_sample_csv"]}">CSV</a>', day=day)
    if not tryit_file:
        tryit_file = P["try_file0"].format(csv=f'<a href="/{files.get("niche_listings", "data/niche-listings-latest.csv")}">CSV</a>')
    costs = f"""<section id="cost"><h2>{P["costs_h2"]}</h2>
<div class="costs">
<div><b>{P["c1_t"]}</b><p>{P["c1_p"]}</p></div>
<div><b>{P["c2_t"]}</b><p>{P["c2_p"]}</p></div>
<div><b>{P["c3_t"]}</b><p>{P["c3_p"]}</p></div>
</div></section>"""
    tryit = f"""<section><div class="try"><b>{P["try_b"]}</b> {tryit_file}
{P["try_alt"].format(build=f'<a href="{loc_builder(lang)}?from={lang}-ai">{P["try_build"]}</a>', apify=f'<a href="{RUN_FALLBACK}?t={lang}" rel="noopener">{P["try_apify"]}</a>')}</p></div></section>"""
    body = (f"<style>{AI_CSS}</style>{apps}<section><h2>{P['uses_h2']}</h2><p class=\"sub\">{P['uses_sub']}</p>"
            f"<div class=\"uses\">{uses_html}</div></section>{convo}{costs}{tryit}")
    js = AI_JS.replace("'Copied ✓'", json.dumps(P["copied"])).replace("'Copy this link:'", json.dumps(P["copy_prompt"]))
    return loc_page(lang, "ai.html", P["title"], P["desc"], body, ctx, T, hero, scripts=js)


# Turkish copy rules (TR-1). Same bans as the English site, in Turkish: no median/medyan/ortanca, no middle half, no
# "first results page", no "automated"/otomatik label claims, no real-time/gerçek zamanlı/anlık veri, no per-keyword prices,
# no "your Etsy data", no "blocked pages charge nothing" (false since PRICE-2), no shop-coverage counts anywhere on the page.
TR_BANNED = re.compile(r"medyan|ortanca|orta(?:daki)?\s+yar[ıi]|ortadaki\s+%\s?50|(?:\b1\.|birinci|ilk)\s+(?:arama\s+)?(?:sonuç\s+)?sayfa|sayfa\s+1\b|"
                       r"otomati[kz]|otomasyon|gerçek\s+zamanl[ıi]|anl[ıi]k\s+veri|anahtar\s+kelime\s+başına|kelime\s+başına\s+20|"
                       r"etsy\s+veriler(?:in|iniz)\b|etsy\s+verin\b|senin\s+etsy\s+veri|"
                       r"engellenen\s+(?:sayfa|arama)\w*\s+(?:için\s+)?(?:ücretsiz|ücret\s+alınmaz|hiçbir\s+şey|bedava)", re.I)
TR_COVERAGE = re.compile(r"\d[\d.,]*\s*\+?\s*(?:etsy\s+)?mağaza(?:yı|dan|nın)?\s+(?:ölç|takip|izl|oku|tara|panel)|"
                         r"panel(?:imiz)?(?:de|deki)\s+[\d.,]+|[\d.,]+\s+mağazalık|ölçülen\s+[\d.,]+\s+mağaza|[\d.,]+\s+ölçülen\s+mağaza", re.I)
TR_PRICE_OK = re.compile(r"1 anahtar kelime \(ilk 20 ilan\) 8¢'den başlar")   # MEMO-1d (2026-10-28, DISCLOSED): 13¢ → live 8¢


# French copy rules (LANG-1, Mark t624u). Same bans as the English site, in French: no médiane / moitié du milieu, no
# "page 1"/"première page", no automatisé/automatique, no temps réel, no per-keyword prices, no "vos données Etsy", no
# "blocked pages charge nothing", no AI client named (generic "chat IA"), no shop-coverage counts anywhere on the page.
FR_BANNED = re.compile(r"m[ée]diane?s?\b|moiti[ée]\s+(?:du\s+)?(?:milieu|centrale)|50\s?%\s+(?:du\s+)?(?:milieu|central)|"
                       r"\bpage\s+1\b|premi[èe]re\s+page|1re\s+page|automatis[ée]e?s?|automatiques?|automatisation|"
                       r"temps\s+r[ée]el|en\s+direct\s+de\s+vos\s+donn|par\s+mot[- ]cl[ée]\s*(?:[:=]|à)?\s*\d|\d\s*(?:¢|\$)\s*(?:par|/)\s*mot[- ]cl[ée]|"
                       r"20\s+(?:annonces\s+)?par\s+mot[- ]cl[ée]|vos\s+donn[ée]es\s+etsy|"
                       r"(?:pages?|recherches?)\s+bloqu[ée]e?s?\s+(?:ne\s+)?(?:co[uû]tent|sont\s+factur)\w*\s+rien|🤖|"
                       r"\bclaude\b|chatgpt|\bgemini\b|copilot|\bcursor\b|perplexity", re.I)
FR_COVERAGE = re.compile(r"\d[\d\s\u00a0.,]*\s*\+?\s*boutiques?\s+(?:etsy\s+)?(?:mesur|suivi|lue|lu\b|analys|dans\s+notre)|"
                         r"notre\s+panel\s+(?:compte|de)\s+[\d\s\u00a0.,]+|[\d\u00a0.,]+\s+boutiques?\s+(?:au|dans\s+le)\s+panel|"
                         r"mesur[ée]\s+[\d\s\u00a0.,]+\s+(?:sur|boutiques)", re.I)
FR_PRICE_OK = re.compile(r"À partir de 8 ¢ pour 1 mot-clé \(les 20 premières annonces\)")   # MEMO-1d: 13 ¢ → live 8 ¢
LOC_RULES = {"tr": (TR_BANNED, TR_COVERAGE, TR_PRICE_OK, "1 anahtar kelime (ilk 20 ilan) 8¢'den başlar"),
             "fr": (FR_BANNED, FR_COVERAGE, FR_PRICE_OK, "À partir de 8 ¢ pour 1 mot-clé (les 20 premières annonces)")}
LANG_SWITCH_OLD = re.compile(r'class="lang"|>EN</a>\s*·|<b>EN</b>\s*·|·\s*<b>TR</b>|·\s*<a[^>]*>TR</a>')


def loc_copy_bad(rel, vt, metas, lang):
    """Locale copy rules on one page's visible text + metas."""
    BAN, COV, _, _ = LOC_RULES[lang]
    return ([f"{rel}: banned {lang} copy '{mt.group(0)}'" for mt in BAN.finditer(vt + " " + metas)] +
            [f"{rel}: shop-coverage count '{mt.group(0)}' (no coverage counts)" for mt in COV.finditer(vt + " " + metas)])


def check_loc(out_dir, en_cta_html, D, lang):
    """TR-1 / LANG-1 guards for /<lang>/index.html (on top of check_public, which scans every page with the English rules)."""
    BAN, COV, OK, ok_txt = LOC_RULES[lang]
    T = load_loc(lang)
    bad = []
    rel = os.path.join(LOC_PATH[lang], "index.html")
    p = os.path.join(out_dir, rel)
    if not os.path.exists(p):
        raise SystemExit(f"{lang} check failed: {rel} missing")
    raw = open(p, encoding="utf-8").read()
    vt = visible_text(raw)
    metas = " ".join(html.unescape(x) for x in DESC_RX.findall(raw))
    if f'<html lang="{lang}">' not in raw:
        bad.append(f'{rel}: missing <html lang="{lang}">')
    if f'<link rel="canonical" href="{SITE_URL}{LOC_PATH[lang]}">' not in raw:
        bad.append(f"{rel}: canonical must be " + SITE_URL + LOC_PATH[lang])
    nb = raw.count(VIEW_BEACON + f"?p={lang}-home")
    if nb != 1 or raw.count(VIEW_BEACON + "?p=") != 1 or "credentials:'omit'" not in raw:
        bad.append(f"{rel}: needs exactly one cookieless page-view beacon p={lang}-home")
    for frm in ("hero", "how", "cta", "nav"):
        if f"{lang}-{frm}" not in raw:
            bad.append(f"{rel}: builder link tag from={lang}-{frm} missing")
    if f"site-store-search?t={lang}" not in raw:
        bad.append(f"{rel}: Store links must carry ?t={lang}")
    bad += loc_copy_bad(rel, vt, metas, lang)
    if COVERAGE_DESC.search(metas):
        bad.append(f"{rel}: shop-coverage count in a meta description/title (DAILY-1)")
    for mt in BANNED_PRICE.finditer(OK.sub(" ", PRICE_OK.sub(" ", vt))):
        bad.append(f"{rel}: stale price line '{mt.group(0)}' (PRICE-1)")
    # price line: identical $/¢ amounts to the English home CTA price line (the default buyer path)
    dm = re.search(r'<div class="disc">(.*?)</div>', raw, re.S)
    em = re.search(r'<div class="disc">(.*?)</div>', en_cta_html, re.S)
    if not dm or not em or money_tokens(dm.group(1), lang) != money_tokens(em.group(1)):
        bad.append(f"{rel}: price line amounts {money_tokens(dm.group(1), lang) if dm else None} != EN home CTA "
                   f"{money_tokens(em.group(1)) if em else None} (update config/i18n/{lang}.json price_line)")
    if not OK.search(vt) and "8¢" in (em.group(1) if em else ""):
        bad.append(f"{rel}: the 8¢ line must keep its scope: '{ok_txt}'")
    top = D["movers"][0]
    if E(top["shop_name"]) not in raw or plus_loc(top["sales_added"], lang) not in vt:
        bad.append(f"{rel}: today's #1 shop / gain missing")
    if bad:
        raise SystemExit(f"{lang} check failed:\n  " + "\n  ".join(bad))
    print(f"{lang} check ok: lang={lang}, beacon {lang}-home, {lang} bans, price amounts = EN", money_tokens(dm.group(1), lang))


def check_tr(out_dir, en_cta_html, D):
    check_loc(out_dir, en_cta_html, D, "tr")


def page_key(rel):
    """'fr/movers/2026-10-07/index.html' -> ('fr', 'movers/2026-10-07/'); 'index.html' -> ('en', '')."""
    rel = rel.replace(os.sep, "/")
    lg = next((k for k, lp, _ in LOCALES if lp and rel.startswith(lp)), "en")
    sub = rel[len(LOC_PATH[lg]):]
    sub = "" if sub == "index.html" else (sub[:-len("index.html")] if sub.endswith("/index.html") else sub)
    return lg, sub


def check_lang(out_dir):
    """LANG-1/LANG-2 (Mark t624u, t627u): every public page has ONE language button (no inline 'EN · TR' links), exists in
    en, fr and tr, carries hreflang en/fr/tr + x-default and the remember-choice redirect, and its button opens the SAME
    page in each language (the click keeps ?query and #hash). Sitemap lists every page in every language."""
    bad, n_, seen = [], 0, {}
    if "location.search+location.hash" not in LANG_JS:
        bad.append("LANG_JS: switching language must keep the query string and #hash")
    sm = open(os.path.join(out_dir, "sitemap.xml"), encoding="utf-8").read()
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            if not f.endswith(".html"):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir).replace(os.sep, "/")
            raw = open(p, encoding="utf-8").read()
            if rel == "home/index.html":   # The seller home base is an English-only app served byte-for-byte from the Worker package.
                if f"<loc>{SITE_URL}home/</loc>" not in sm:
                    bad.append(f"{rel}: not in sitemap.xml")
                continue
            if 'http-equiv="refresh"' in raw or '<meta name="ep-lang" content="en-only">' in raw:   # REPORTS-1: checked by check_reports
                continue
            n_ += 1
            if raw.count('<details class="lsel">') != 1:
                bad.append(f"{rel}: needs exactly one language button")
            if LANG_SWITCH_OLD.search(raw):
                bad.append(f"{rel}: old inline EN · TR language links are back")
            lg, sub = page_key(rel)
            seen.setdefault(sub, set()).add(lg)
            if f'<html lang="{lg}">' not in raw:
                bad.append(f'{rel}: missing <html lang="{lg}">')
            if hreflang_links(sub) not in raw:
                bad.append(f"{rel}: hreflang en/fr/tr/x-default missing")
            if "localStorage.getItem('ep_lang')" not in raw:
                bad.append(f"{rel}: remember-choice script missing")
            for lg2, _, nm in LOCALES:
                if f'href="{loc_url(lg2, sub)}" hreflang="{lg2}" lang="{lg2}" data-lang="{lg2}" data-k=1' not in raw:
                    bad.append(f"{rel}: language button must open {loc_url(lg2, sub)} ({nm})")
            if f"<loc>{SITE_URL}{LOC_PATH[lg]}{sub}</loc>" not in sm:
                bad.append(f"{rel}: not in sitemap.xml")
    for sub, lgs in sorted(seen.items()):
        miss = [lg for lg, _, _ in LOCALES if lg not in lgs]
        if miss:
            bad.append(f"/{sub}: no {'/'.join(miss)} version")
    if bad:
        raise SystemExit("lang check failed:\n  " + "\n  ".join(bad))
    print(f"lang check ok: {n_} pages ({len(seen)} x {len(LOCALES)} languages), one button each, same-page mapping, hreflang + sitemap")


def money_set(text, lang="en"):
    """Every $/¢ amount on a page, normalised across languages (fr '6 $', '0,5 ¢', '1 234,50 $'; tr '$12,50', '1.000')."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\u00a0", " ").replace("\u202f", " ")
    if lang == "fr":
        t = re.sub(r"(\d) (?=\d{3}\b)", r"\1", t)
        t = re.sub(r"(\d),(\d)", r"\1.\2", t)
        t = re.sub(r"(\d+(?:\.\d+)?) ?\$", r"$\1", t)
    elif lang == "tr":
        t = re.sub(r"(\b[1-9]\d{0,2})\.(\d{3})(?!\d)", r"\1\2", t)   # 1.000 (thousands); $0.005 stays a decimal
        t = re.sub(r"(\d),(\d{1,2})(?!\d)", r"\1.\2", t)
    else:
        t = re.sub(r"(\d),(\d{3})", r"\1\2", t)
    return sorted(set(x.replace(" ", "") for x in re.findall(r"\$\d+(?:\.\d+)?|\d+(?:\.\d+)?\s?¢", t)))


EN_LEFTOVER = re.compile(r"\b(?:the|and|with|your|you|this|that|what|which|from|for|of|per|run|report|sales|shops?|listings?|"
                         r"price|prices|charge|top|niche|download|free|more|today|days?|added|lifetime|typical|how|our|we|it|is|are)\b", re.I)
EN_OK = re.compile(r"(?:Etsy |publicrecords )?(?:Shop Sales Tracker|Search Scraper)|Apify Console → Settings → API & Integrations|Try for free|"
                   r"Etsy Pulse by publicrecords|Etsy, Inc\.|etsy-pulse|“[^”]{1,60}”|\bRun\b", re.I)


def check_loc_pages(out_dir, lang):
    """LANG-2 guards for every /<lang>/ page: right lang/canonical/beacon, links stay in the language (builder from=<lang>-*,
    Store ?t=<lang>), the language's copy bans + coverage rule, no AI client named outside the tested connect card (title,
    meta, h1 and taglines generic), same $/¢ amounts as the English page, and no untranslated English sentences."""
    T = load_loc(lang)
    lp = LOC_PATH[lang]
    bad, n_ = [], 0
    for root, _, fs in os.walk(os.path.join(out_dir, lp)):
        for f in fs:
            if not f.endswith(".html"):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir).replace(os.sep, "/")
            raw = open(p, encoding="utf-8").read()
            n_ += 1
            lg, sub = page_key(rel)
            pg = re.sub(r"\.html$", "", sub).rstrip("/") or "home"
            if f'<link rel="canonical" href="{SITE_URL}{lp}{sub}">' not in raw:
                bad.append(f"{rel}: canonical must be {SITE_URL}{lp}{sub}")
            beac = re.findall(re.escape(VIEW_BEACON) + r"\?p=([a-z0-9-]+)", raw)
            if len(beac) != 1 or not beac[0].startswith(lang + "-") or "credentials:'omit'" not in raw:
                bad.append(f"{rel}: needs exactly one cookieless beacon p={lang}-* (has {beac})")
            body_ = re.sub(r'(?is)<details class="lsel">.*?</details>|<link rel="alternate"[^>]*>', " ", raw)
            for h in re.findall(r'(?:href|action)="([^"]*)"', body_):
                hu = html.unescape(h)
                if hu.startswith(SITE_URL):
                    hu = "/" + hu[len(SITE_URL):]
                if re.match(r"/(?!assets/|data/)", hu) and not hu.startswith("/" + lp):
                    bad.append(f"{rel}: link to an English page '{hu[:60]}'")
                if re.match(r"(?:assets|data)/", hu):
                    bad.append(f"{rel}: relative asset link '{hu[:60]}' (must be root-absolute)")
                if re.search(r"(?:^|/)run\.html", hu):
                    if not hu.startswith("/" + lp + BUILDER):
                        bad.append(f"{rel}: builder link outside {lp} '{hu[:60]}'")
                    fm = re.search(r"[?&]from=([^&#]*)", hu)
                    if fm and not fm.group(1).startswith(lang + "-"):
                        bad.append(f"{rel}: builder link tag from={fm.group(1)} (needs {lang}-*)")
                if hu.startswith(R + "site-") and f"t={lang}" not in hu:
                    bad.append(f"{rel}: Store link without ?t={lang} '{hu[:70]}'")
            for v in re.findall(r'name="from" value="([^"]*)"', raw):
                if not v.startswith(lang + "-"):
                    bad.append(f"{rel}: form from={v} (needs {lang}-*)")
            # copy rules: a client may be named only inside its tested connect card on ai.html
            raw_ = re.sub(r'(?s)<div class="app">.*?</div>\s*</div>|<div class="app">.*?</ol></div>', " ", raw) if sub == "ai.html" else raw
            vt = visible_text(raw_)
            metas = " ".join(html.unescape(x) for x in DESC_RX.findall(raw))
            bad += loc_copy_bad(rel, vt, metas, lang)
            for mt in AI_CLIENT_RX.finditer(vt + " " + metas):
                bad.append(f"{rel}: AI client named outside its connect card '{mt.group(0)}' (use the generic AI chat wording)")
            h1 = re.search(r"<h1>(.*?)</h1>", raw, re.S)
            ttl = re.search(r"<title>(.*?)</title>", raw, re.S)
            for part in ((h1.group(1) if h1 else ""), (ttl.group(1) if ttl else ""), metas):
                if AI_CLIENT_RX.search(html.unescape(part)):
                    bad.append(f"{rel}: AI client named in title/meta/h1")
            if COVERAGE_DESC.search(metas):
                bad.append(f"{rel}: shop-coverage count in a meta description/title (DAILY-1)")
            # same $/¢ amounts as the English page
            enp = os.path.join(out_dir, (sub + "index.html") if (sub == "" or sub.endswith("/")) else sub)
            if sub and os.path.exists(enp):
                ev = visible_text(open(enp, encoding="utf-8").read())
                lv = visible_text(raw)
                if money_set(lv, lang) != money_set(ev):
                    bad.append(f"{rel}: $/¢ amounts {money_set(lv, lang)} != English page {money_set(ev)}")
            # untranslated English: sentences of common English words outside product names / quoted search terms
            left = EN_OK.sub(" ", visible_text(re.sub(r'(?is)<a class="nm"[^>]*>.*?</a>|<span class="nm"[^>]*>.*?</span>|<a class="track"[^>]*>.*?</a>|<h3>“.*?”</h3>|<li>\d+\. .*?</li>|<div class="snap">.*?</div>', " ", raw)))
            hits = [m.group(0) for m in re.finditer(r"(?:\b[A-Za-z']+\b[ ,]+){0,2}\b[A-Za-z']+\b", left)
                    if len(EN_LEFTOVER.findall(m.group(0))) >= 2]
            if hits:
                bad.append(f"{rel}: untranslated English? {hits[:4]}")
    if lang and (T.get("builder")):
        bt = " ".join(T["builder"].values())
        bad += loc_copy_bad(f"{lp}{BUILDER} (builder strings)", visible_text(bt), "", lang)
    if bad:
        raise SystemExit(f"{lang} pages check failed:\n  " + "\n  ".join(bad))
    print(f"{lang} pages check ok: {n_} pages, beacons {lang}-*, links stay in /{lp}, bans, no client names, $/¢ = English")


# ---------------------------------------------------------------- EXACT-1 guard
# Mark (2026-10-08, standing rule): public pages show only exact, unscaled sales numbers with the real window stated. The
# 7-day panel rollup (data/panel/<cut>/) is ~99% scaled up from shorter reads, so none of its sales figures, its 7-day/
# "this week" wording, or its CSVs may appear on the site. Exact figures come from data/daily-movers/ (counter pairs).
SCALED_WORDS = re.compile(r"\b7[- ]day\b|\b7 days\b|\bseven days\b|\bthis week\b|\bin a week\b|\bweek vs lifetime\b|\bweek to\b|"
                          r"\bweek-on-week\b|\bscaled (?:to|up)\b|\b7 günde\b|\b7 günlük\b|\bbu hafta|\bhaftanın\b|\btek haftada\b|\bson 7 gün|"
                          r"\b7 jours\b|\bsept jours\b|\bcette semaine\b|\bde la semaine\b|\ben une (?:seule )?semaine\b|\bsur une semaine\b|"
                          r"\bhebdomadaire|\bextrapol[ée]e?s? (?:à|sur)", re.I)
SCALED_COLS = ("sales_7d_delta", "total_7d_delta", "median_7d_delta", "top_shop_7d_delta")
SALES_NUM = re.compile(r"\+\s?(\d{1,3}(?:[.,\u00a0\u202f]\d{3})+|\d+)(?![.,\u00a0\u202f]?\d|\s?%)|\b(\d{1,3}(?:[.,\u00a0\u202f]\d{3})+|\d+)\s+(?:sales|satış|ventes)", re.I)


def scaled_figures():
    """Every sales figure in the scaled panel cuts that is not also an exact figure (>= 100, to skip small-number collisions)."""
    scaled, exact = set(), set()
    roots = [os.path.join(ROOT, "data", "panel"), os.environ.get("INTERNAL_PANEL_FULL", "/workspace/x-etsypulse/internal/panel-full")]
    for root in roots:
        for f in glob.glob(os.path.join(root, "*", "*.csv")):
            for r in read_csv(f):
                for k in SCALED_COLS:
                    if r.get(k) not in (None, ""):
                        scaled.add(int(float(r[k])))
        for f in glob.glob(os.path.join(root, "*", "meta.json")):
            m_ = json.load(open(f, encoding="utf-8"))
            for k in ("total_7d_delta_ge_min", "total_7d_delta_ge_min_known_category"):
                if m_.get(k) is not None:
                    scaled.add(int(m_[k]))
    for f in glob.glob(os.path.join(DM_DIR, "*", "*.csv")):
        rows_ = read_csv(f)
        if f.endswith("movers.csv"):   # the home KPI 'sales added by today's top 10'
            exact.add(sum(int(float(r["sales_added"])) for r in rows_[:PUBLIC_N]))
        for r in rows_:
            for k in ("sales_added", "sales_before", "sales_total", "top_shop_added", "shops"):
                if r.get(k) not in (None, ""):
                    exact.add(int(float(r[k])))
    # REPORTS-2: the niche sales pages are exact counter pairs too (data/sales-niches/<snapshot>.json, balanced snapshots only)
    for f in glob.glob(os.path.join(ROOT, "data", "sales-niches", "*.json")):
        S_ = json.load(open(f, encoding="utf-8"))
        exact.update(int(S_[k]) for k in ("clean_pairs", "clean_pairs_gaining", "snapshot_rows") if S_.get(k) is not None)
        for pg_ in S_.get("pages", []):
            exact.update(int(pg_[k]) for k in ("shops", "shops_gaining", "sales_added"))
            for t_ in pg_["top"]:
                exact.update(int(t_[k]) for k in ("sales_added", "sales_before", "sales_total"))
        exact.update(int(x_["shops"]) for x_ in S_.get("skipped", []) if x_.get("shops") is not None)
    return {v for v in scaled - exact if v >= 100}


def check_exact(out_dir, D):
    bad = []
    sc = scaled_figures()
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir)
            if f.endswith(".csv"):
                head = open(p, encoding="utf-8").readline()
                if any(k in head for k in SCALED_COLS) or "_7d" in head:
                    bad.append(f"{rel}: scaled 7-day panel CSV on the public site")
                continue
            if not f.endswith(".html"):
                continue
            raw = open(p, encoding="utf-8").read()
            txt = visible_text(raw) + " " + " ".join(html.unescape(x) for x in DESC_RX.findall(raw))
            t_ = re.search(r"<title>(.*?)</title>", raw, re.S)
            txt += " " + (html.unescape(t_.group(1)) if t_ else "")
            for mt in SCALED_WORDS.finditer(txt):
                bad.append(f"{rel}: scaled-data wording '{mt.group(0)}'")
            for mt in SALES_NUM.finditer(txt):
                v = int(re.sub(r"[.,\u00a0\u202f]", "", mt.group(1) or mt.group(2)))
                if v in sc:
                    bad.append(f"{rel}: sales figure {mt.group(0).strip()} comes from the scaled 7-day panel")
    if bad:
        raise SystemExit("exact check failed (EXACT-1: exact, unscaled sales numbers only):\n  " + "\n  ".join(sorted(set(bad))))
    print(f"exact check ok: no scaled 7-day figures/wording/CSVs ({len(sc)} scaled values blocked), window {dm_win(D)}")


# ---------------------------------------------------------------- public checks
import re as _re
# t591u (Mark 2026-10-08): the hero says the dataset grows every day instead of the "N gaining, 500+ sales, ranked here"
# and "Gains scaled to 7 days where a shop has N days of reads" chips; check_public keeps those lines from coming back.
GROWTH_LINE = "Our dataset grows every day as we read more Etsy shops."
UNCLEAR_LINES = _re.compile(r"ranked here|gaining,\s*\d+\+\s*sales|gains scaled to 7 days (?:where|from)|scaled to 7 days where", _re.I)
BANNED = _re.compile(r"\bmedian\b|middle half|\bpage[ -]1\b|7-day pace|\biqr\b", _re.I)
# PRICE-1 (t566u): a price on a page must be what the default buyer path charges. MCP-2 is live (Etsy Search 0.2.10
# LRdhNvPXU8Yei84J8, default maxItems 20, owner run 5jf38ytVjcPMi7nm3 = 20 rows = $0.125), so "13¢" is allowed ONLY as
# "13¢ for 1 keyword" with the top-20-listings scope (PRICE_OK is removed before BANNED_PRICE runs). maxItems caps the whole
# run, not each keyword: "13¢ per keyword", "20 per keyword", any ¢/$ "per keyword" price, 63¢ and a bare 13¢ stay banned.
PRICE_OK = _re.compile(r"(?:from\s+)?8\s?¢ for 1 keyword\s*(?:\(top 20 listings\)|,?\s*(?:and\s+)?(?:the\s+)?top 20 listings)", _re.I)
# MEMO-1d (2026-10-28, DISCLOSED): live Etsy Search price is 0.4¢/row + 0.005¢/start, so 20 rows ≈ 8¢. "8¢" is now
# allowed ONLY in the PRICE_OK scope (a bare 8¢ is banned, as 13¢ was); 13¢, 63¢ and "$6 per 1,000" stay banned as stale.
# PRICE-2 (Master read-back 21:11 ET): Etsy Search 0.2.11 serves the most recent cached rows (data_source "cache", as_of)
# when Etsy blocks a keyword on both tries, charged per row delivered, so "Blocked pages charge nothing" is false. Shop Sales
# Tracker is exactly actor-start $0.005 + shop-row $0.003 (0.2.14); the two lookup events are gone. Never "real-time".
STALE_PRICE = _re.compile(r"blocked (?:pages?|searche?s?|reads?) (?:charges?|costs?) nothing|blocked pages are never charged|\bnever charged\b|"
                          r"\blookups?\b|shop[- ]history[- ]records?|velocity[- ]records?|\$0?\.05 per (?:shop|record|lookup)|\$0?\.10? per (?:shop|record|lookup)|"
                          r"\$0\.003 per shop plus|usually under \$0\.02|real[- ]?time|\bautomated\b|🤖", _re.I)
BANNED_PRICE = _re.compile(r"(?:[¢$]|cents?)\s*[\d.,]*\s*(?:per|/|a|for each|each)\s+keyword|\b20 (?:listings )?(?:per|/|for each|each) keyword|\b13\s?¢|\b13 cents\b|(?<![\d.,])8\s?¢|\b8 cents\b|\$0\.08\b|\$6 per 1,000|\b63\s?¢|\b63 cents\b|≈\s?\$0\.13\b|\$0\.13\b|\$0\.63\b|top 20 listings\)?\s*(?:for|=|≈|:)|\b20 listings\s*(?:for|=|≈|:)", _re.I)


def unesc_link(d):
    return {**d, "url": html.unescape(d["url"])}


def visible_text(h):
    """What a visitor can read: page text plus <title> and meta/og descriptions (scripts, styles and tags removed)."""
    metas = " ".join(_re.findall(r'<meta[^>]+(?:name|property)="(?:description|og:title|og:description|twitter:title|twitter:description)"[^>]+content="([^"]*)"', h))
    body = _re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", h)
    body = _re.sub(r"(?s)<[^>]+>", " ", body)
    return html.unescape(body + " " + metas)


DESC_RX = _re.compile(r'<meta[^>]+(?:name|property)="(?:description|og:description|twitter:description|og:title|twitter:title)"[^>]+content="([^"]*)"')
# DAILY-1: no shop-coverage count in any meta/og/twitter description or title (X shows the home one under our posts).
COVERAGE_DESC = _re.compile(r"measured shops|in our panel|shops (?:tracked|measured|read)|\b\d[\d,]*\+?\s+(?:measured\s+|tracked\s+)?(?:Etsy\s+)?shops\b(?!\.)", _re.I)


def redirect_page(target, label="Daily Movers", beacon="movers-old", hash_=""):
    """MOVERS-2: static redirect for a retired URL (GitHub Pages cannot send a 301). EXACT-1: optional #anchor."""
    u = SITE_URL + target
    tail = f'+(location.hash||"{hash_}")' if hash_ else "+location.hash"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Etsy Pulse: {label}</title>'
            f'<link rel="canonical" href="{u}"><meta name="robots" content="noindex,follow">'
            f'<meta http-equiv="refresh" content="0; url=/{target}{hash_}">'
            f'{view_js(beacon)}<script>location.replace("/{target}"+location.search{tail})</script></head>'
            f'<body><p>Moved to <a href="/{target}{hash_}">{label}</a>.</p></body></html>')


# t619u: shop-coverage counts and the 'one read so far / need a second' line must never come back in visible text,
# meta, or builder strings (panel size, measured count, read-once count, 'measured N of M').
COVERAGE_VISIBLE = _re.compile(
    r"need a second|one read so far|read once so far|have one read|\b\d[\d,]*\s+(?:etsy\s+)?shops in our panel|panel lists|"
    r"measured of [\d,]+|\b\d[\d,]*\s+(?:measured|tracked)\s+shops|\b\d[\d,]*\s+with a measured sales figure|"
    r"\b\d[\d,]*\s+shops have a measured|shops with a measured sales figure:\s*\d|"
    r"\b\d[\d,]*\s+(?:more\s+)?have (?:been read|a measured)", _re.I)


def check_public(out_dir, meta=None):
    """Fail the build if a public file breaks the rules: banned robot words in visible text / CSV headers / builder strings,
    or a report CSV with more than PUBLIC_N rows (niche listings: PUBLIC_N per keyword)."""
    bad = []
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir)
            if f.endswith(".html"):
                vt = visible_text(open(p, encoding="utf-8").read())
                for mt in BANNED.finditer(vt):
                    bad.append(f"{rel}: banned word '{mt.group(0)}'")
                for mt in BANNED_PRICE.finditer(FR_PRICE_OK.sub(" ", TR_PRICE_OK.sub(" ", PRICE_OK.sub(" ", vt)))):
                    bad.append(f"{rel}: stale price line '{mt.group(0)}' (PRICE-1)")
                for mt in STALE_PRICE.finditer(vt):
                    bad.append(f"{rel}: stale/false price or banned copy '{mt.group(0)}' (PRICE-2)")
                # AI-PAGE-2: only clients with a committed real-test pass are named; no "your Etsy data" (t559u).
                for k, rx in CLIENT_NAME_RX.items():
                    if k not in TESTED_CLIENTS:
                        for mt in _re.finditer(rx, vt):
                            bad.append(f"{rel}: untested client named '{mt.group(0)}' (AI-PAGE-2, TESTED_CLIENTS)")
                raw = open(p, encoding="utf-8").read()
                for k, rx in {"cursor": r"cursor://", "vscode": r"vscode:mcp", "chatgpt": r"chatgpt\.com"}.items():
                    if k not in TESTED_CLIENTS and _re.search(rx, raw):
                        bad.append(f"{rel}: untested client link '{rx}' (AI-PAGE-2)")
                for mt in UNCLEAR_LINES.finditer(vt + " " + " ".join(html.unescape(x) for x in DESC_RX.findall(raw))):
                    bad.append(f"{rel}: removed line '{mt.group(0)}' is back (t591u)")
                for mt in COVERAGE_VISIBLE.finditer(vt + " " + " ".join(html.unescape(x) for x in DESC_RX.findall(raw))):
                    bad.append(f"{rel}: shop-coverage count / removed line '{mt.group(0)}' (t619u)")
                if _re.search(r"your Etsy data", vt, _re.I):
                    bad.append(f"{rel}: 'your Etsy data' (t559u)")
                for dsc in DESC_RX.findall(raw):
                    dsc = html.unescape(dsc)
                    if f == "index.html" and COVERAGE_DESC.search(dsc) or _re.search(r"\d[\d,]*\+?\s+(?:measured|tracked)\s+shops|shops in our panel|\d[\d,]*\+?\s+shops\s+(?:tracked|measured)", dsc, _re.I):
                        bad.append(f"{rel}: shop-coverage count in a meta description/title '{dsc[:80]}' (DAILY-1)")
                # SITE-2: any "N shops in our panel" / measured count must be the live snapshot's value, never a stale literal.
                if meta:
                    cv_ = cov_of(meta)
                    for mt in _re.finditer(r"([\d,]+)\s+shops in our panel|panel lists ([\d,]+) shops|of ([\d,]+) shops in our panel", vt):
                        v_ = int(next(g for g in mt.groups() if g).replace(",", ""))
                        if v_ != cv_.get("panel_shops"):
                            bad.append(f"{rel}: panel count {v_:,} != snapshot manifest {cv_.get('panel_shops')} (SITE-2)")
                    if f == "index.html" and rel == "index.html":
                        tv_ = tracked_count(meta)
                        hits_ = [int(x.replace(",", "")) for x in _re.findall(r"Tracking ([\d,]+) Etsy shops", vt)]
                        if tv_ and not hits_:
                            bad.append(f"{rel}: live tracked-shop count missing from home (SITE-2)")
                        for v_ in hits_:
                            if v_ != tv_:
                                bad.append(f"{rel}: tracked count {v_:,} != snapshot manifest {tv_} (SITE-2)")
            elif f.endswith(".csv"):
                rows = list(csv.reader(open(p, encoding="utf-8")))
                if rows and BANNED.search(",".join(rows[0])):
                    bad.append(f"{rel}: banned word in CSV header")
                body = rows[1:]
                if "niche-listings" in f:
                    per = {}
                    for r_ in body:
                        per[r_[0]] = per.get(r_[0], 0) + 1
                    if per and max(per.values()) > PUBLIC_N:
                        bad.append(f"{rel}: {max(per.values())} rows for one keyword (max {PUBLIC_N})")
                elif f.startswith("ai-sample-"):   # SITE-1: one run, all rows, must equal the dataset item count
                    S_ = load_ai_sample()
                    if not S_ or S_["meta"]["run_id"] not in f or len(body) != S_["meta"]["dataset_item_count"] or len(body) > AI_SAMPLE_MAX:
                        bad.append(f"{rel}: {len(body)} rows; must equal its run's dataset item count and be <= {AI_SAMPLE_MAX}")
                elif "niche-summary" not in f and len(body) > PUBLIC_N:
                    bad.append(f"{rel}: {len(body)} rows (max {PUBLIC_N})")
            elif f == "builder.js":
                for lit in _re.findall(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'', open(p, encoding="utf-8").read()):
                    t = visible_text(lit[0] or lit[1])
                    if BANNED.search(t):
                        bad.append(f"{rel}: banned word in text '{t[:60]}'")
                    if STALE_PRICE.search(t):
                        bad.append(f"{rel}: stale/false price or banned copy in text '{t[:60]}' (PRICE-2)")
                    if COVERAGE_VISIBLE.search(t) or _re.search(r"panel_shops|shops_measured\)", t):
                        bad.append(f"{rel}: shop-coverage count in builder text '{t[:60]}' (t619u)")
    # DOMAIN-1: every canonical / og:url / sitemap / robots URL uses SITE_URL; once on the custom domain, no github.io URL
    # may remain in any public page (github.io now 301s to the custom domain).
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            if not f.endswith((".html", ".xml", ".txt")):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir)
            raw = open(p, encoding="utf-8").read()
            for mt in _re.finditer(r'<link rel="canonical" href="([^"]+)"|<meta property="og:url" content="([^"]+)"|<loc>([^<]+)</loc>|^Sitemap: (\S+)', raw, _re.M):
                u = next(g for g in mt.groups() if g)
                if not u.startswith(SITE_URL):
                    bad.append(f"{rel}: URL '{u}' does not use the site base {SITE_URL} (DOMAIN-1)")
            if SITE_URL != GITHUB_IO_URL and "geminigeorge22.github.io" in raw:
                bad.append(f"{rel}: legacy github.io URL left after the custom-domain switch (DOMAIN-1)")
    # BEACON-1 guards: every page carries exactly one cookieless page-view beacon; no page links straight to an Apify Store
    # page or the MCP setup page / Claude connector dialog (those go through logged worker /r/ hand-offs).
    direct = _re.compile(r'href="(https://(?:apify\.com/publicrecords/|mcp\.apify\.com/?\?tools=|claude\.ai/new\?modal=add-custom-connector)[^"]*)"')
    for f in sorted(os.listdir(out_dir)):
        if not f.endswith(".html"):
            continue
        h = open(os.path.join(out_dir, f), encoding="utf-8").read()
        nb = h.count(VIEW_BEACON + "?p=")
        if nb != 1:
            bad.append(f"{f}: {nb} page-view beacons (need exactly 1)")
        if "credentials:'omit'" not in h:
            bad.append(f"{f}: page-view beacon must be cookieless (credentials:'omit')")
        for mt in direct.finditer(h):
            bad.append(f"{f}: direct hand-off link {mt.group(1)[:80]} (use the worker /r/ slug)")
    bj = os.path.join(out_dir, "assets", "builder.js")
    if os.path.exists(bj) and "https://apify.com/publicrecords/" in open(bj, encoding="utf-8").read():
        bad.append("assets/builder.js: direct Store link (use /r/site-store-*)")
    # LINKS-1 (Mark t584u): public pages link only www.etsypulse.ca for our own pages: no URL shorteners, no github.io, and
    # workers.dev only as the publicrecords-redirect worker's logged /r/<slug> hand-offs and /e/<event> beacons (BEACON-1).
    short_rx = _re.compile(r"\b(?:tinyurl\.com|bit\.ly|t\.ly|is\.gd|rebrand\.ly|cutt\.ly)/[^\s\"'<)]*", _re.I)
    wd_rx = _re.compile(r"(?:https?:)?//([a-z0-9.-]+\.workers\.dev)(/[^\s\"'<)]*)?", _re.I)
    wd_ok = _re.compile(r"^(?:/r/[a-z0-9-]+(?:\?[^\s\"'<)]*)?|/e/(?:[a-z0-9-]+)?(?:\?[^\s\"'<)]*)?|/?)$")
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            if not f.endswith((".html", ".xml", ".txt", ".js")):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir)
            raw = open(p, encoding="utf-8").read()
            for mt in short_rx.finditer(raw):
                bad.append(f"{rel}: URL shortener link '{mt.group(0)[:60]}' (link https://www.etsypulse.ca pages instead)")
            for mt in wd_rx.finditer(raw):
                host, path = mt.group(1).lower(), mt.group(2) or ""
                # The home base on GitHub Pages calls its own API (Mark, 2026-12-28). Only this exact base, only in this file.
                if os.path.normpath(rel) == os.path.join("home", "index.html") and mt.group(0) == "https://etsy-pulse-home.fmf-x402.workers.dev":
                    continue
                if host != "publicrecords-redirect.publicrecords.workers.dev" or not wd_ok.match(path):
                    bad.append(f"{rel}: workers.dev URL '{mt.group(0)[:80]}' is not a logged /r/ hand-off or /e/ beacon")
            if f.endswith(".js") and SITE_URL != GITHUB_IO_URL and "geminigeorge22.github.io" in raw:
                bad.append(f"{rel}: legacy github.io URL left after the custom-domain switch (DOMAIN-1)")
    if bad:
        raise SystemExit("public check failed:\n  " + "\n  ".join(bad))
    print("public check ok: no banned words, every report <= %d rows" % PUBLIC_N)


# ---------------------------------------------------------------- DAILY MOVERS (Mark t613u): /movers/, /movers/<date>/, /tr/movers/
# Daily "Etsy's biggest movers": top shops by sales added in the shortest window the panel supports (scripts/movers_rank.py,
# config/movers.json). Data: data/daily-movers/<snapshot_date>/ written by the box publish loop. Pages live in subfolders,
# so every link here is root-absolute. The CTA tagline + its two links come only from config/movers.json.
DM_DIR = os.path.join(ROOT, "data", "daily-movers")


def movers_cfg():
    return json.load(open(os.path.join(ROOT, "config", "movers.json"), encoding="utf-8"))


def dm_days():
    return sorted(d for d in os.listdir(DM_DIR) if re.match(r"\d{4}-\d{2}-\d{2}$", d)
                  and os.path.exists(os.path.join(DM_DIR, d, "movers.csv"))) if os.path.isdir(DM_DIR) else []


def dm_load(day):
    d = os.path.join(DM_DIR, day)
    meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    cast = lambda rows: [{**r, "rank": int(r["rank"]), "sales_added": int(r["sales_added"]), "sales_before": int(r["sales_before"]),
                          "sales_total": int(r["sales_total"]), "pct_added": float(r["pct_added"] or 0)} for r in rows]
    pct_p = os.path.join(d, "pct.csv")
    nich_p = os.path.join(d, "niches.csv")
    nich = ([{**r, "rank": int(r["rank"]), "sales_added": int(r["sales_added"]), "shops": int(r["shops"]),
              "top_shop_added": int(r["top_shop_added"])} for r in read_csv(nich_p)][:PUBLIC_N]
            if os.path.exists(nich_p) and meta.get("niche_window_days") else [])
    ris_p = os.path.join(d, "rising.csv")
    return {"day": day, "meta": meta, "movers": cast(read_csv(os.path.join(d, "movers.csv")))[:PUBLIC_N],
            "pct": cast(read_csv(pct_p))[:PUBLIC_N] if os.path.exists(pct_p) else [], "niches": nich,
            "rising": cast(read_csv(ris_p))[:PUBLIC_N] if os.path.exists(ris_p) else []}


def dm_win(D, lang="en", T=None):
    """EXACT-1: the real window of the shop lists, e.g. 'Sales added in 2 days, Oct 5 → Oct 7'."""
    w, frm, day = int(D["meta"]["window_days"]), D["meta"]["from_date"], D["day"]
    if lang != "en":
        M = T["movers"]
        return (M["win_1"] if w == 1 else M["win_n"]).format(n=w, frm=short_date(frm, lang, T), to=short_date(day, lang, T))
    return f"Sales added in {'24 hours' if w == 1 else f'{w} days'}, {short_date(frm)} → {short_date(day)}"


def dm_span(D, lang="en"):
    w = int(D["meta"]["window_days"])
    if lang == "fr":
        return "en 24 heures" if w == 1 else f"en {w} jours"
    return ("24 saatte" if w == 1 else f"{w} günde") if lang == "tr" else ("in 24 hours" if w == 1 else f"in {w} days")


def dm_has_niches():
    ds = dm_days()
    return bool(ds) and bool(dm_public(dm_load(ds[-1]))["niches"])


def short_date(iso, lang="en", T=None):
    d_ = dt.date.fromisoformat(iso)
    if lang == "en":
        return d_.strftime("%b %-d")
    return f"{d_.day} {(T.get('months_short') or T['months'])[d_.month - 1]}"


def dm_rows(rows, key, lang="en", T=None):
    L = (T or {}).get("movers", {})
    num = lambda x: n_loc(x, lang)
    pl = lambda x: plus_loc(x, lang)
    if key == "sales_added":
        hd_last = L.get("col_added", "Sales added") if lang != "en" else "Sales added"
    else:
        hd_last = L.get("col_pct", "Growth") if lang != "en" else "Growth"
    cols_ = (L.get("cols") if lang != "en" else None) or ["#", "Shop", "Category", "Total sales", "Before", "Size vs #1"]
    if key != "sales_added":
        cols_ = cols_[:4] + [L.get("col_added", "Sales added") if lang != "en" else "Sales added"] + cols_[5:]
    hd = (f'<div class="hd" role="row"><span>{cols_[0]}</span><span>{cols_[1]}</span><span>{cols_[2]}</span>'
          f'<span class="r">{cols_[3]}</span><span class="r">{cols_[4]}</span><span>{cols_[5]}</span><span class="r">{hd_last}</span></div>')
    maxv = rows[0][key] if rows else 1
    out = [hd]
    for r in rows:
        w = max(2, round(100 * r[key] / maxv)) if maxv else 0
        cat = ((cat_loc(r["category"], T) if lang != "en" else leaf(r["category"])) if r["category"] else "")
        chip = f'<span class="c" title="{E(r["category"])}">{E(cat)}</span>' if cat else "<span></span>"
        big = pl(r["sales_added"]) if key == "sales_added" else (
            ("%" + dec_tr(r["pct_added"], 1)) if lang == "tr" else ("+" + dec_loc(r["pct_added"], 1, lang) + "\u00a0%" if lang == "fr" else f"+{r['pct_added']:.1f}%"))
        out.append(
            f'<div class="{"row top3" if r["rank"] <= 3 else "row"}" role="row"><span class="rk">{r["rank"]}</span>'
            f'<a class="nm" href="{E(r["shop_url"])}" rel="nofollow noopener">{E(r["shop_name"])}</a>'
            f'<span class="meta">{chip}{track_shop_a(lang, T, r["shop_name"])}'
            f'<span><b>{num(r["sales_total"])}</b><em> {L.get("row_total", "total sales") if lang != "en" else "total sales"}</em></span>'
            + (f'<span><em>{L.get("row_before", "was ") if lang != "en" else "was "}</em><b>{num(r["sales_before"])}</b></span></span>' if key == "sales_added"
               else f'<span><b>{pl(r["sales_added"])}</b><em> {L.get("row_sales", "sales") if lang != "en" else "sales added"}</em></span></span>')
            + f'<span class="bar"><i style="width:{w}%"></i></span><span class="big">{big}</span></div>')
    cols = "34px minmax(150px,1.3fr) minmax(120px,1fr) 110px 150px minmax(80px,.8fr) 100px"
    return f'<div class="tc" role="table" style="--cols:{cols}">{"".join(out)}</div>'


def dm_niche_rows(rows, lang="en", T=None):
    """NICHES (Mark t620u): top niches by sales added. Columns: #, niche, department, shops behind it, top shop, bar, sales added."""
    L = (T or {}).get("movers", {})
    tr = lang != "en"
    num = lambda x: n_loc(x, lang)
    pl = lambda x: plus_loc(x, lang)
    cols_ = L.get("niche_cols") if tr else ["#", "Niche", "Department", "Shops", "Top shop", "Size vs #1", "Sales added"]
    nm_tr, dp_tr = L.get("niche_names", {}), L.get("dept_names", {})
    hd = (f'<div class="hd" role="row"><span>{cols_[0]}</span><span>{cols_[1]}</span><span>{cols_[2]}</span>'
          f'<span class="r">{cols_[3]}</span><span>{cols_[4]}</span><span>{cols_[5]}</span><span class="r">{cols_[6]}</span></div>')
    maxv = rows[0]["sales_added"] if rows else 1
    out = [hd]
    for r in rows:
        w = max(2, round(100 * r["sales_added"] / maxv)) if maxv else 0
        key = r["category"].split(" > ")[-1].strip()
        name = nm_tr.get(key, r["niche"]) if tr else r["niche"]
        dk = r["category"].split(" > ")[0].strip()
        dname = dp_tr.get(dk, dept(r["category"])) if tr else dept(r["category"])
        out.append(
            f'<div class="{"row top3" if r["rank"] <= 3 else "row"}" role="row"><span class="rk">{r["rank"]}</span>'
            f'<span class="nm" title="{E(r["category"])}">{E(name)}</span>'
            f'<span class="meta"><span class="c">{E(dname)}</span>'
            f'<span><em>{L.get("row_shops", "shops: ") if tr else "shops: "}</em><b>{num(r["shops"])}</b></span>'
            f'<span class="ld"><em>{L.get("row_top", "top: ") if tr else "top: "}</em><a href="{E(r["top_shop_url"])}" rel="nofollow noopener">{E(r["top_shop"])}</a>'
            f' {track_shop_a(lang, T, r["top_shop"])} <b>{pl(r["top_shop_added"])}</b></span></span>'
            f'<span class="bar"><i style="width:{w}%"></i></span><span class="big">{pl(r["sales_added"])}</span></div>')
    cols = "34px minmax(150px,1.2fr) minmax(110px,.9fr) 70px minmax(150px,1.1fr) minmax(80px,.8fr) 100px"
    return f'<div class="tc" role="table" style="--cols:{cols}">{"".join(out)}</div>'


DM_CSS = """.tagline{background:linear-gradient(135deg,#FD5E02,#ff8a3d);color:#fff;border-radius:18px;padding:22px 22px 18px;margin:26px 0}
.tagline h2{color:#fff;margin:0 0 6px;font-size:26px;letter-spacing:-.02em}.tagline p{margin:0 0 14px;color:#fff;opacity:.95}
.tagline .btn{background:#fff;color:#c2410c;display:inline-block;margin:0 8px 8px 0;border-radius:999px;padding:10px 18px;font-weight:800}
.tagline .btn.ghost{background:transparent;color:#fff;border:2px solid #fff}
.tagline .disc{font-size:12.5px;color:#fff;opacity:.9;margin-top:6px}
.dmwin{display:inline-block;background:var(--chip);border-radius:999px;padding:3px 12px;font-size:14px;font-weight:700;margin:0 0 12px}
.jump{display:inline-block;margin:0 0 0 10px;font-weight:700;font-size:14px}
#niches{scroll-margin-top:70px}
.arch{display:flex;flex-wrap:wrap;gap:8px}.arch a{background:var(--chip);color:var(--ink);border-radius:999px;padding:5px 12px;font-weight:600;font-size:14px}
"""


def dm_tagline(lang, T, price_disc, src):
    C = movers_cfg()
    L = cta_l = C["cta_links"]
    if lang != "en":
        M = T["movers"]
        p, b1, b2 = M["tag_p"], M["tag_btn_browser"], M["tag_btn_ai"]
    else:
        p = ("Any niche, any list of shops: run the same report right here in your browser, "
             "or connect our tools to your AI chat and just ask.")
        b1, b2 = "Run a report in your browser →", "Use it in your AI chat →"
    sep = "&amp;" if "?" in L["browser"] else "?"
    lp = "/" + LOC_PATH[lang].rstrip("/") if lang != "en" else ""   # LANG-2: /fr/run.html, /fr/ai.html
    return (f'<section class="tagline"><h2>{E(C["tagline"][lang])}</h2><p>{E(p)}</p>'
            f'<a class="btn" href="{lp}{L["browser"]}{sep}from={src}">{E(b1)}</a>'
            f'<a class="btn ghost" href="{lp}{cta_l["claude"]}{"&amp;" if "?" in cta_l["claude"] else "?"}from={src}">{E(b2)}</a>'
            f'<div class="disc">{price_disc}</div></section>')


def dm_public(D):
    """Withhold every niche-ranking surface while the producer's niche verdict is held."""
    if not D["meta"].get("niche_from_date"):
        return D
    held = (dt.date.fromisoformat(D["day"]) - dt.date.fromisoformat(D["meta"]["niche_from_date"])).days > 1
    return dict(D, niches=[]) if held else D


def dm_page(out_dir, D, days, ctx, lang="en", archive=False):
    """One movers page. lang en: /movers/ (latest) or /movers/<day>/ (archive); lang tr/fr: /<lang>/movers/ (latest)."""
    T = load_loc(lang if lang != "en" else "tr")
    M = T["movers"]
    day, meta = D["day"], D["meta"]
    w, frm = int(meta["window_days"]), meta["from_date"]
    top = D["movers"][0]
    tr = lang != "en"   # any translated locale (tr, fr)
    pl = lambda x: plus_loc(x, lang)
    rel = f"movers/{day}/" if archive else "movers/"   # LANG-2: every day exists in every language
    path = LOC_PATH[lang] + rel
    url = SITE_URL + path
    sd = short_date(day, lang, T)
    if tr:
        title = M["title"].format(date=sd + (f" {day[:4]}" if archive else ""))
        h1 = M["h1"].format(date=sd)
        win = (M["win_1"] if w == 1 else M["win_n"]).format(n=w, frm=short_date(frm, lang, T), to=sd)
        lede = M["lede"]
        desc = M["desc"].format(shop=top["shop_name"], gain=pl(top["sales_added"]), win=(win[:1].lower() + win[1:]) if lang == "fr" else win)
        h2a, suba, h2b, subb = M["h2_added"], M["sub_added"], M["h2_pct"], M["sub_pct"].format(min=n_loc(meta.get("pct_min_base_sales") or 1000, lang))
        price = T["price_line"]
        eyebrow = M["eyebrow"]
        method = (M.get("method_1") if w == 1 and M.get("method_1") else M["method"]).format(n=w)
    else:
        title = f"Etsy's biggest movers, {sd}" + (f" {day[:4]}" if archive else "") + " | Etsy Pulse"
        h1 = f"Etsy's biggest movers, {sd}"
        win = (f"Sales added in 24 hours, {short_date(frm)} → {sd}" if w == 1 else f"Sales added in {w} days, {short_date(frm)} → {sd}")
        lede = "The Etsy shops that added the most sales, read straight from their public Etsy sales counters. New list every day."
        desc = f"{top['shop_name']} added {plus(top['sales_added'])} sales ({win.lower()}). Today's top 10 Etsy movers from public sales counters."
        h2a, suba = "Top 10 by sales added", "Tap a shop to open it on Etsy. Bar = size vs #1."
        h2b = "Biggest jumps for their size"
        subb = f"Sales added as a share of what the shop had sold before, shops with {n(meta.get('pct_min_base_sales') or 1000)}+ sales."
        price = re.search(r'<div class="disc">(.*?)</div>', cta(ctx), re.S).group(1)
        eyebrow = "Etsy Pulse · Daily movers"
        method = (f"Sales added = the shop's public Etsy sales counter on the last day minus the same counter "
                  f"{'one day' if w == 1 else f'{w} days'} earlier, both read on those exact dates. Nothing is scaled or estimated. "
                  "Shops we didn't read on both dates, rounded counters, counters that went down and implausible jumps are left out. "
                  "These are the biggest movers among the shops we read, not all of Etsy.")
    beacon = (f"{lang}-movers-day" if archive else f"{lang}-movers") if tr else ("movers-day" if archive else "movers-daily")
    lp = LOC_PATH[lang]
    if tr:
        nav = loc_nav(lang, ctx, "movers/", T)
    else:
        nav = "".join(f'<a href="/{"" if h == "index.html" else h}"{" class=on" if h == "movers/" else ""}>{t}</a>' for h, t in nav_items(ctx))
    # LANG-2: every day (latest and archive) exists in en/fr/tr, so the button opens the same day in each language
    lsw = lang_menu(lang, rel)
    alt = hreflang_links(rel) + lang_redirect_js(lang, rel)
    arch = ""
    past = [x for x in reversed(days) if x != day][:30]
    if past:
        arch = (f'<section><h2>{M["earlier"] if tr else "Earlier days"}</h2><div class="arch">' +
                "".join(f'<a href="/{lp}movers/{x}/">{short_date(x, lang, T) if tr else short_date(x)}, {x[:4]}</a>' for x in past) + "</div></section>")
    if archive:
        arch = f'<p class="note"><a href="/{lp}movers/">{M["see_today"] if tr else "See today&#x27;s movers →"}</a></p>' + arch
    NC = movers_cfg().get("niche_list", {})
    nich_sec, jump = "", ""
    if D.get("niches"):
        nw, nfrm = int(meta["niche_window_days"]), meta["niche_from_date"]
        mins, share = meta.get("niche_min_shops") or NC.get("min_shops", 10), round(100 * (meta.get("niche_max_top_shop_share") or NC.get("max_top_shop_share", 0.5)))
        if tr:
            nwin = (M["win_1"] if nw == 1 else M["win_n"]).format(n=nw, frm=short_date(nfrm, lang, T), to=sd)
            nh2, nsub, jl = M["h2_niches"], (M.get("sub_niches_1") if nw == 1 and M.get("sub_niches_1") else M["sub_niches"]).format(n=nw, min=mins, share=share), M["niche_jump"]
        else:
            nwin = (f"Sales added in 24 hours, {short_date(nfrm)} → {sd}" if nw == 1 else f"Sales added in {nw} days, {short_date(nfrm)} → {sd}")
            nh2, jl = "Fastest-growing niches", "Fastest-growing niches ↓"
            nsub = (f"Each niche is an Etsy category. Sales added = what the shops in it added over the same "
                    f"{'24 hours' if nw == 1 else f'{nw} days'}, summed. A niche needs at least {mins} shops with clean reads, "
                    f"and no single shop can be more than {share}% of its total.")
        jump = f'<a class="jump" href="#niches">{E(jl)}</a>'
        nich_sec = (f'<section id="niches"><div class="dmwin">{E(nwin)}</div><h2>{E(nh2)}</h2><p class="sub">{E(nsub)}</p>'
                    f'{dm_niche_rows(D["niches"], lang, T)}</section>')
        method += " " + (M["niche_method"] if tr else
                         "Niches: the same clean counter pairs, summed by the shop's Etsy category and ranked by total sales added. "
                         "Shops without a known category are not counted. These are the niches we read, not all of Etsy.")
    pct_sec = (f'<section><h2>{h2b}</h2><p class="sub">{E(subb)}</p>{dm_rows(D["pct"], "pct_added", lang, T)}</section>'
               if D["pct"] else "")
    og = SITE_URL + "og.png?v=" + ctx["cut"]
    body = f"""<section><div class="dmwin">{E(win)}</div>{jump}<h2>{h2a}</h2><p class="sub">{E(suba)}</p>
{dm_rows(D["movers"], "sales_added", lang, T)}</section>
{nich_sec}
{dm_tagline(lang, T, price, beacon)}
{pct_sec}
{arch}
<section class="method"><h3>{M["method_h"] if tr else "How we count"}</h3><p>{E(method)}</p></section>"""
    foot = (f'<p>{T["footer_1"]}</p>{track_shop_footer_p(lang, T)}<p>{E(T["footer_2"].format(cut=date_loc(day, T), snap=date_loc(day, T)))}</p>' if tr else
            '<p><b>Etsy Pulse</b> is published by publicrecords, and the data comes from our own tools: the publicrecords Etsy Shop Sales Tracker panel '
            '(public shop sales counters). We built them and we sell them, so weigh the links accordingly.</p>'
            + track_shop_footer_p("en")
            + f'<p>Counters read through {E(nice_date(day))}. Not affiliated with, endorsed by, or sponsored by Etsy, Inc. Etsy is a trademark of Etsy, Inc.</p>')
    ld = {"@context": "https://schema.org", "@type": "Dataset", "name": h1, "description": desc, "url": url,
          "dateModified": day, "temporalCoverage": f"{frm}/{day}", "creator": {"@type": "Organization", "name": "publicrecords"},
          "isAccessibleForFree": True, "license": "https://creativecommons.org/licenses/by/4.0/"}
    html_ = f"""<!doctype html>
<html lang="{lang}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{url}">
{alt}
<meta name="theme-color" content="{ORANGE}">
<link rel="icon" href="/assets/favicon.ico" sizes="any"><link rel="icon" type="image/png" sizes="32x32" href="/assets/favicon-32.png">
<link rel="apple-touch-icon" href="/assets/apple-touch-icon.png">
<meta property="og:type" content="website"><meta property="og:site_name" content="Etsy Pulse">{f'<meta property="og:locale" content="{T["og_locale"]}">' if tr else ""}
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{og}">
<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:site" content="@EtsyPulse">
<meta name="twitter:title" content="{E(title)}"><meta name="twitter:description" content="{E(desc)}">
<meta name="twitter:image" content="{og}">
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
<style>{CSS}{DM_CSS}</style>
<link rel="stylesheet" href="/assets/builder.css?v={ctx['cut']}-b1">
</head><body>
<header class="top"><div class="wrap"><a class="brand" href="/{LOC_PATH[lang]}"><img src="/assets/logo-96.png" alt="" width="30" height="30">Etsy Pulse</a>
<a class="x" href="{X_URL}" rel="noopener">{follow_html(T) if tr else '<span class="fw">Follow </span>@EtsyPulse'}</a>{lsw}</div></header>
<nav class="tabs" aria-label="{E(T["nav"].get("aria", "Reports")) if tr else "Reports"}"><div class="wrap">{nav}</div></nav>
<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:30px"><div class="eyebrow">{E(eyebrow)}</div>
<h1>{E(h1)}</h1><p class="lede">{E(lede)}</p></div></div>
<main class="wrap">
{body}
</main>
<footer><div class="wrap">{foot}</div></footer>
{LANG_JS}
{view_js(beacon)}
</body></html>
"""
    p = os.path.join(out_dir, path)
    os.makedirs(p, exist_ok=True)
    open(os.path.join(p, "index.html"), "w", encoding="utf-8").write(html_)
    return path


def build_daily_movers(out_dir, ctx):
    days = dm_days()
    if not days:
        return []
    paths = []
    for dday in days:
        Dd = dm_public(dm_load(dday))
        for lg, _, _ in LOCALES:   # LANG-2: /movers/<day>/, /fr/movers/<day>/, /tr/movers/<day>/
            paths.append(dm_page(out_dir, Dd, days, ctx, lg, archive=True))
    D = dm_public(dm_load(days[-1]))
    paths.insert(0, dm_page(out_dir, D, days, ctx, "en"))
    paths.insert(1, dm_page(out_dir, D, days, ctx, "tr"))
    paths.insert(2, dm_page(out_dir, D, days, ctx, "fr"))
    # public CSVs (top 10 each, dated + latest)
    for k in ("movers", "pct", "niches", "rising"):
        rows_ = D[k]
        if rows_:
            for nm in (f"daily-{k}-{days[-1]}.csv", f"daily-{k}-latest.csv"):
                write_public_csv(os.path.join(out_dir, "data", nm), rows_)
    return paths


def check_movers(out_dir, en_cta_html):
    """DAILY MOVERS guards on top of check_public (which already scans every .html for banned copy)."""
    if not dm_days():
        return
    C = movers_cfg()
    bad = []
    ok_desc = _re.compile(r"\d[\d,.]*\s+(?:etsy\s+)?shops\b|shops (?:tracked|measured|read)|in our panel|mağaza|\d[\d\s\u00a0,.]*\s+boutiques", _re.I)
    for root, _, fs in os.walk(out_dir):
        for f in fs:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, out_dir)
            if f != "index.html" or "movers" not in rel:
                continue
            raw = open(p, encoding="utf-8").read()
            lg = next((k for k, lp, _ in LOCALES if lp and rel.startswith(lp.rstrip("/") + os.sep)), "en")
            tr = lg != "en"
            if raw.count(VIEW_BEACON + "?p=") != 1 or "credentials:'omit'" not in raw:
                bad.append(f"{rel}: needs exactly one cookieless page-view beacon")
            tag = C["tagline"][lg]
            if E(tag) not in raw:
                bad.append(f"{rel}: CTA tagline from config/movers.json missing")
            for k in ("browser", "claude"):
                want = ("/" + LOC_PATH[lg].rstrip("/") if tr else "") + C["cta_links"][k]
                if f'href="{want}' not in raw:
                    bad.append(f"{rel}: CTA link {want} missing")
            for dsc in DESC_RX.findall(raw):
                dsc = html.unescape(dsc)
                if ok_desc.search(dsc) or COVERAGE_DESC.search(dsc):
                    bad.append(f"{rel}: coverage count in meta/og '{dsc[:80]}'")
            vt = visible_text(raw)
            if _re.search(r"\b\d[\d,.]*\s+(?:measured\s+|tracked\s+)?shops\b(?!\s+(?:that|with))", vt, _re.I) and not tr:
                bad.append(f"{rel}: shop-coverage count in visible text")
            if tr:
                bad += loc_copy_bad(rel, vt, " ".join(html.unescape(x) for x in DESC_RX.findall(raw)), lg)
            dm = _re.search(r'<div class="disc">(.*?)</div>', raw, _re.S)
            em = _re.search(r'<div class="disc">(.*?)</div>', en_cta_html, _re.S)
            if not dm or money_tokens(dm.group(1), lg) != money_tokens(em.group(1)):
                bad.append(f"{rel}: price line amounts differ from the EN home CTA")
            if not f'<link rel="canonical" href="{SITE_URL}' in raw:
                bad.append(f"{rel}: canonical missing")
    for need in ("movers/index.html", os.path.join("tr", "movers", "index.html"), os.path.join("fr", "movers", "index.html")):
        if not os.path.exists(os.path.join(out_dir, need)):
            bad.append(f"{need} missing")
        elif dm_public(dm_load(dm_days()[-1]))["niches"]:
            raw = open(os.path.join(out_dir, need), encoding="utf-8").read()
            if raw.count('id="niches"') != 1 or raw.count('href="#niches"') != 1:
                bad.append(f"{need}: niche section (#niches) or its jump link missing")
    if bad:
        raise SystemExit("movers check failed:\n  " + "\n  ".join(bad))
    print("movers check ok:", len(dm_days()), "day(s), tagline + CTA links + beacons + price line")


# ---------------------------------------------------------------- build
def build(out_dir):
    pc = cuts("panel")
    if not pc:
        raise SystemExit("no data/panel/<cut>/ — run scripts/export_panel_cut.py")
    P = load_panel(pc[-1])
    # DAILY-1: cuts are daily now. Breakouts compare with the newest cut at least 7 days older (a week-on-week view);
    # until one exists, with the previous cut. The page names the date it compares with.
    _cur = dt.date.fromisoformat(pc[-1])
    _wk = [x for x in pc[:-1] if (_cur - dt.date.fromisoformat(x)).days >= 7]
    prev = load_panel(_wk[-1] if _wk else pc[-2]) if len(pc) >= 2 else None
    nc = cuts("niche")
    N = load_niche(nc[-1]) if nc else None
    meta = P["meta"]
    cut, snap = P["cut"], meta["snapshot_date"]
    _newest_snap = dt.date.fromisoformat(snap)   # SITE-UNSTICK-1: niche line age is measured against the newest snapshot, as held_check does

    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(os.path.join(out_dir, "data"))
    shutil.copytree(os.path.join(ROOT, "assets"), os.path.join(out_dir, "assets"))
    if os.path.isfile(os.path.join(ROOT, "home", "index.html")):
        os.makedirs(os.path.join(out_dir, "home"))
        shutil.copyfile(os.path.join(ROOT, "home", "index.html"), os.path.join(out_dir, "home", "index.html"))

    # downloads (dated + latest alias)
    files = {}
    # EXACT-1 (Mark 2026-10-08): no public download of the scaled 7-day panel lists. Exact lists ship as
    # data/daily-{movers,pct,niches,rising}-<day>.csv from build_daily_movers().
    if not dm_days():
        raise SystemExit("EXACT-1: no data/daily-movers/<day>/ (exact counter pairs): refusing to publish sales figures")
    D = dm_public(dm_load(dm_days()[-1]))
    files["rising"] = f"data/daily-rising-{D['day']}.csv"
    if N:
        for k in ("summary", "listings"):
            src = os.path.join(ROOT, "data", "niche", N["cut"], f"{k}.csv")
            rows_ = read_csv(src)
            if k == "listings":   # top PUBLIC_N results per keyword
                seen = {}
                rows_ = [x for x in sorted(rows_, key=lambda x: (x["query"], int(float(x.get("position") or 0))))
                         if seen.setdefault(x["query"], []).append(1) or len(seen[x["query"]]) <= PUBLIC_N]
            for nm in (f"niche-{k}-{N['cut']}.csv", f"niche-{k}-latest.csv"):
                write_public_csv(os.path.join(out_dir, "data", nm), rows_)
            files["niche_" + k] = f"data/niche-{k}-{N['cut']}.csv"
        files["niche_listings_rows"] = len(rows_)

    S = load_ai_sample()
    if S:
        kwslug = re.sub(r"[^a-z0-9]+", "-", S["meta"]["queries"][0].lower()).strip("-")
        nm = f"ai-sample-{kwslug}-{S['meta']['run_id']}.csv"
        shutil.copyfile(os.path.join(AI_SAMPLE_DIR, "listings.csv"), os.path.join(out_dir, "data", nm))
        files["ai_sample"], files["ai_sample_csv"] = S, f"data/{nm}"

    # panel coverage for the report builder (numbers come from meta.json written at publish time)
    _c = cov_of(meta)
    with open(os.path.join(out_dir, "data", "coverage.json"), "w", encoding="utf-8") as fh:
        json.dump({"snapshot_date": snap, "as_of": nice_date((_c.get("series") or [{"date": snap}])[-1]["date"]),
                   "panel_shops": _c.get("panel_shops"), "shops_read_once": _c.get("shops_read_once"),
                   "shops_measured": _c.get("shops_measured"), "shops_measured_7d_span": _c.get("shops_measured_7d_span"),
                   "series": _c.get("series") or []}, fh)
    # MOVERS-2: movers.html folded into /movers/. EXACT-1: categories.html -> /movers/#niches, breakouts.html -> /movers/
    # (both were built on the scaled 7-day panel); Rising Shops is rebuilt from exact counter pairs.
    pages = ["index.html", "ai.html", BUILDER] + (["rising.html"] if D["rising"] else [])
    if niche_prices_fresh(N, _newest_snap) and any((r.get("listings") or 0) >= 20 for r in N["rows"]):
        pages.append("niche.html")
    if dm_days():
        pages.insert(1, "movers/")
    pages.append(COMPARE)   # COMPARE-1: not a nav tab; linked from cards and replies (www.etsypulse.ca/compare)
    ld = {"@context": "https://schema.org", "@type": "Dataset", "name": "Etsy Pulse: Etsy shops and niches by sales added",
          "description": "Etsy shops and niches that added the most sales, from exact public shop sales counter reads on two dates. Updated daily.",
          "url": SITE_URL, "dateModified": D["day"], "temporalCoverage": f"{D['meta']['from_date']}/{D['day']}",
          "creator": {"@type": "Organization", "name": "publicrecords"},
          "isAccessibleForFree": True, "license": "https://creativecommons.org/licenses/by/4.0/"}
    ctx = {"pages": pages, "cut": cut, "snap": snap, "ld": ld}
    og_ok = og_image(out_dir, D)
    m, c, r = P["movers"], P["categories"], P["rising"]

    cv = cov_of(meta)
    meas = cv.get("shops_measured")
    # t619u: no shop-coverage counts (panel size / measured / read once) anywhere in public copy.
    src_line = (f'<p class="note">Source: publicrecords Velocity panel, cut {E(cut)}, counters read through {E(snap)}. '
                f'Ranked: shops with ≥{meta["min_lifetime_sales"]} lifetime sales whose sales counter went up.</p>')

    ni = niche_insights(N) if "niche.html" in pages else []
    win, span, sd_ = dm_win(D), dm_span(D), short_date(D["day"])
    a, b = D["movers"][0], D["movers"][1]
    nz, rz = D["niches"], D["rising"]

    # ---- overview (EXACT-1: every sales figure is an exact counter pair over the stated window; no scaled 7-day panel numbers)
    kpis = f"""<div class="kpis">
<div class="kpi"><div class="v">{plus(a['sales_added'])}</div><div class="l">#1 shop, sales added {span}: {E(a['shop_name'])}</div></div>
""" + (f"""<div class="kpi"><div class="v">{E(nz[0]['niche'])}</div><div class="l">Top niche: {plus(nz[0]['sales_added'])} {span}, shops behind it: {nz[0]['shops']}</div></div>
""" if nz else "") + f"""<div class="kpi"><div class="v">{plus(sum(x['sales_added'] for x in D['movers']))}</div><div class="l">Sales added {span} by today's top {len(D['movers'])} shops</div></div>
""" + (f"""<div class="kpi"><div class="v">{plus(rz[0]['sales_added'])}</div><div class="l">#1 shop under 1,000 sales: {E(rz[0]['shop_name'])}</div></div>
""" if rz else "") + "</div>"
    hero = f"""<div class="hero">{PULSE_SVG}<div class="wrap">
<div class="eyebrow">Etsy Pulse · Updated daily · Counters read through {nice_date(D['day'])}</div>
<h1>Etsy shops and niches on the move</h1>
<p class="lede">The Etsy shops and niches adding the most sales, read straight from public Etsy sales counters. Exact counts, window stated.</p>
{homebase_cta()}
{hero_cta()}
<div class="chips"><span>{E(win)}</span><span>{E(GROWTH_LINE)}</span>{tracking_chip(meta)}</div>
</div></div>"""
    over_ins = [f"#1 <b>{E(a['shop_name'])}</b> added <b>{plus(a['sales_added'])}</b> sales {span}, "
                f"{a['sales_added'] / b['sales_added']:.1f}× the #2 shop ({E(b['shop_name'])}, {plus(b['sales_added'])})."]
    if nz:
        over_ins.append(f"<b>{E(nz[0]['niche'])}</b> lead the niches: <b>{plus(nz[0]['sales_added'])}</b> {span} across {nz[0]['shops']} shops. "
                        f"The top shop, {E(nz[0]['top_shop'])}, is {pct(nz[0]['top_shop_added'] / nz[0]['sales_added'])} of that.")
    if D["pct"]:
        j = D["pct"][0]
        over_ins.append(f"Biggest jump for its size: <b>{E(j['shop_name'])}</b> added {plus(j['sales_added'])}, "
                        f"<b>{j['pct_added']:.1f}%</b> of everything it had sold before.")
    if rz:
        over_ins.append(f"Small shop to watch: <b>{E(rz[0]['shop_name'])}</b> ({n(rz[0]['sales_total'])} lifetime sales) added {plus(rz[0]['sales_added'])} {span}.")
    over_ins += ni[:1]

    def mini(rows, f_name, f_val, k=3):
        return "<ul class=mini>" + "".join(
            f'<li><span class="nm">{E(f_name(x))}</span><b>{f_val(x)}</b></li>' for x in rows[:k]) + "</ul>"

    CL = custom_links(meta)
    cards = [("rising.html", "Rising Shops", sd_, "Shops with under 1,000 lifetime sales that added the most sales.",
              mini(rz, lambda x: x["shop_name"], lambda x: plus(x["sales_added"])))] if rz else []
    # NAV-1 (Mark t623u): home cards in nav order: AI, Daily Movers, Fastest-growing niches, then the rest
    lead = [("ai.html", "✦ AI", "ask", "Connect our tools to your AI chat and just ask about any niche or list of shops.",
             '<ul class=mini><li><span class="nm">“Top shops in backpacks right now?”</span></li>'
             '<li><span class="nm">“What do top sellers charge for aprons?”</span></li>'
             '<li><span class="nm">“How fast is this Etsy shop selling?”</span></li></ul>')]
    if "movers/" in pages:
        _D = D
        lead.append(("movers/", "⚡ Daily Movers", short_date(_D["day"]), "Today's top 10 Etsy shops by sales added. New list every day.",
                     mini(_D["movers"], lambda x: x["shop_name"], lambda x: plus(x["sales_added"]))))
        if _D["niches"]:
            lead.append(("movers/#niches", "📈 Fastest-growing niches", short_date(_D["day"]), "Today's top 10 Etsy niches by sales added. New list every day.",
                         mini(_D["niches"], lambda x: x["niche"], lambda x: plus(x["sales_added"]))))
    cards = lead + cards
    if "niche.html" in pages:
        nr = [x for x in N["rows"] if (x.get("listings") or 0) >= 20]
        cards.append(("niche.html", "Niche Prices", f"{len(nr)}", f"What top sellers charge, and their badges, in the niches of the top movers, {niche_age_phrase(N, _newest_snap)}.",
                      mini(nr, lambda x: x["keyword"], lambda x: f"typical {money(x['price_median'])}")))
    cards_html = "".join(f'<a class="rcard" href="{h}"><div class="t">{t}<span>{k}</span></div><div class="d">{d}</div>{mn}</a>'
                         for h, t, k, d, mn in cards)
    body = f"""{fresh_box(nice_date(D['day']), f"{len(D['movers'])} movers · " + (f"{len(nz)} niches · " if nz else "") + f"{len(rz)} rising", cut)}
{kpis}
<section>{insights_block(over_ins, "Today's takeaways")}</section>
<section id="reports"><h2>Reports</h2><p class="sub">Each report has its own page, a plain-English read and a CSV.</p>
<div class="grid">{cards_html}</div></section>
<section><div class="dmwin">{E(win)}</div><h2>Top 10 movers</h2><p class="sub">The shops that added the most sales. Bar = size vs #1. <a href="movers/">Full daily list →</a></p>
{dm_rows(D["movers"], "sales_added")}
{more50(CL["movers"]["url"], " movers", CL["movers"]["ready"], "site-home")}</section>
<section class="method" id="method"><h2>How we measure</h2>
<h3>Sales added</h3><p>{E(D['meta']['method'])} Lifetime sales and the gain come from the public sales counter on each Etsy shop page.
Niches: the same counter pairs summed by the shop's Etsy category.</p>
<h3>Coverage</h3><p>A shop's sales gain can only be computed once its counter has been read on two different days. {coverage_line(meta)}
These are not all of Etsy: they are the shops and niches we read.</p>
{"<h3>Niche prices</h3><p>" + niche_cadence_sentence(N, _newest_snap) + " The set is the top results of an Etsy search (US shopper, Etsy's best-match order, first results page) for keywords taken from the top movers' categories. Typical price is the middle price of those results; most charge = the middle 50% of prices.</p>" if "niche.html" in pages else ""}
<h3>Free top {PUBLIC_N}, your own top {CUSTOM_N}</h3><p>Free reports show the top {PUBLIC_N}. For the top {CUSTOM_N}, or any other niche or category, run your own report: the button under each report opens the report page already set up.</p></section>"""
    # DAILY-1: no shop-coverage count in the description (X shows it under posts; check_public enforces it).
    desc_home = (f"Etsy's biggest movers, {sd_}: {a['shop_name']} {plus(a['sales_added'])} sales {span}"
                 + (f"; {nz[0]['niche']} lead the niches ({plus(nz[0]['sales_added'])})"
                    if nz and not niche_window_held(D, _newest_snap) else "") + ". From public Etsy sales counters.")
    w = lambda name, html_: open(os.path.join(out_dir, name), "w", encoding="utf-8").write(html_)
    w("index.html", page("index.html", f"Etsy Pulse: Etsy shops and niches on the move ({nice_date(D['day'])})", desc_home, body, ctx, hero, footer_date=D["day"]))

    def simple_hero(eyebrow, h1, lede):
        return (f'<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:30px"><div class="eyebrow">{eyebrow}</div>'
                f'<h1>{h1}</h1><p class="lede">{lede}</p>{hero_cta()}<div class="chips"><span>{E(win)}</span>'
                + '</div></div></div>')

    # ---- MOVERS-2 (Mark t619u): the old 7-day Top Movers page is folded into Daily Movers. movers.html stays only as a
    # redirect (GitHub Pages has no 301: canonical + meta refresh + location.replace, query string kept) and is not in nav/sitemap.
    w("movers.html", redirect_page("movers/"))

    # ---- EXACT-1: categories.html (scaled 7-day category rollup) -> Fastest-growing niches; breakouts.html -> Daily Movers
    w("categories.html", redirect_page("movers/", "Fastest-growing niches", "categories-old", "#niches"))
    w("breakouts.html", redirect_page("movers/", "Daily Movers", "breakouts-old"))

    # ---- rising (exact counter pairs, window stated)
    if rz:
        ri = [f"<b>{E(rz[0]['shop_name'])}</b> ({n(rz[0]['sales_total'])} lifetime sales) added <b>{plus(rz[0]['sales_added'])}</b> sales {span}, "
              f"{rz[0]['pct_added']:.1f}% of everything it had sold before."]
        body = f"""{fresh_box(nice_date(D['day']), f"top {len(rz)}", cut)}<section>{insights_block(ri)}{report_btn("site-rising", "Etsy Shop Sales Tracker", "Watch small shops in your niche and catch the next riser early.")}</section>
<section><div class="dmwin">{E(win)}</div><h2>Fastest shops under 1,000 lifetime sales</h2><p class="sub">Same exact counter reads as Daily Movers, shops with under 1,000 lifetime sales. These are the ones to learn from if you're early.</p>
{dm_rows(rz, "sales_added")}
{more50(CL["rising"]["url"], " small shops", CL["rising"]["ready"], "site-rising")}
{dl(files['rising'], f'Download CSV (top {len(rz)}, {D["day"]})')}<p class="note">{E(D['meta']['method'])}</p></section>"""
        w("rising.html", page("rising.html", f"Fastest-rising small Etsy shops ({sd_}) | Etsy Pulse",
                              f"Small Etsy shops (under 1,000 sales) that added the most sales {span}. {rz[0]['shop_name']} added {plus(rz[0]['sales_added'])}.",
                              body, ctx, simple_hero("Report · Rising Shops", "Rising Shops", "Small shops adding sales fast: under 1,000 lifetime sales."),
                              footer_date=D["day"]))

    # ---- niche
    if "niche.html" in pages:
        nr = [x for x in N["rows"] if (x.get("listings") or 0) >= 20]
        cards = []
        for x in nr:
            bands = [(k[5:], int(v or 0)) for k, v in x.items() if k.startswith("band ")]
            tot = sum(v for _, v in bands) or 1
            segs = "".join(f'<i style="width:{100 * v / tot:.1f}%;background:{BAND_COLORS[i]}">{v if v / tot > .08 else ""}</i>'
                           for i, (_, v) in enumerate(bands) if v)
            leg = "".join(f'<span><i style="background:{BAND_COLORS[i]}"></i>{E(lbl)}</span>' for i, (lbl, _) in enumerate(bands))
            cards.append(f"""<div class="nc"><h3>“{E(x['keyword'])}”</h3>
<div class="from">from {E(leaf(x['from_category']) if x['from_category'] else 'hot categories')} · top {int(x['listings'])} results{(' · Etsy shows ' + n(x['etsy_total_results']) + ' results') if x.get('etsy_total_results') else ''}</div>
<div class="stats"><div><b>{money(x['price_median'])}</b><span>typical price</span></div>
<div><b>{money(x['price_p25'])}–{money(x['price_p75'])}</b><span>most charge</span></div>
<div><b>{pct(x['bestseller_share'])}</b><span>Bestseller badge</span></div></div>
<div class="bands">{segs}</div><div class="legend">{leg}</div>
<div class="facts"><span>Free shipping <b>{pct(x['free_shipping_share'])}</b></span><span>Typical shop reviews <b>{n(x['median_shop_reviews'] or 0)}</b></span></div>
<a class="more" href="{niche_link(x['keyword'], 'site-niche-top50')}">Want the top {CUSTOM_N} for “{E(x['keyword'])}”? Run your own report →</a></div>""")
        skipped = [x["keyword"] for x in N["rows"] if (x.get("listings") or 0) < 20]
        kws = [k["keyword"] for k in N["meta"]["keywords"]]
        missing = [k for k in kws if k not in [x["keyword"] for x in nr]]
        miss_note = (f" Not shown (fewer than 20 listings captured this run): {', '.join(missing)}." if missing else "")
        body = f"""{fresh_box(nice_date((N['meta'].get('captured_at') or N['cut'])[:10]), f"{N['meta']['rows']['listings']} listings · {len(nr)} niches", cut, "niche")}<section>{insights_block(ni)}{report_btn("site-niche", "Etsy Search Scraper", "Get this price breakdown for your own keyword: the top results as a spreadsheet.")}</section>
<section><h2>What top sellers charge in the niches of the top movers</h2><p class="sub">Keywords come from the top categories on {nice_date(N['cut'])}. Prices are what Etsy shows US shoppers in the top search results (Etsy's best-match order).</p>
<div class="niche">{''.join(cards)}</div>
{more50(niche_link(src="site-niche-top50-any"), " results", True)}
{dl(files['niche_summary'], f"Download summary CSV ({len(N['rows'])} keywords)")} {dl(files['niche_listings'], f"Download listings CSV (top {PUBLIC_N} per keyword, {files['niche_listings_rows']} rows)")}
<p class="note">Source: publicrecords Etsy Search Scraper, captured {E((N['meta'].get('captured_at') or '')[:16].replace('T', ' '))} UTC, {N['meta']['rows']['listings']} listings.{E(miss_note)}</p></section>"""
        w("niche.html", page("niche.html", f"Etsy niche prices: {', '.join(x['keyword'] for x in nr)} | Etsy Pulse",
                             f"What top Etsy sellers charge, how prices spread and how many have a Bestseller badge, in the niches of the top movers on {nice_date(N['cut'])}.",
                             body, ctx, simple_hero("Report · Niche Prices", "Niche Prices", f"What top Etsy sellers charge in the niches of the top movers on {nice_date(N['cut'])}.")))

    # ---- report builder (run.html): Sign in with Apify, run our Actors on the visitor's account, report in-page
    builder_hero = (f'<div class="hero">{PULSE_SVG}<div class="wrap" style="padding-bottom:52px"><div class="eyebrow">Etsy Pulse · Custom report</div>'
                    '<h1>Make your own Etsy report</h1><p class="lede">Pick a report, type a niche or a few shops, press Run. '
                    'Charts, plain-English takeaways and a spreadsheet in a few minutes. No code, no API keys.</p></div></div>')
    body = """<div id="builder" class="bld"><noscript><div class="berr">The report page needs JavaScript. You can still run our tools directly on Apify:
<a href="https://publicrecords-redirect.publicrecords.workers.dev/r/site-store-search">Etsy Search Scraper</a> · <a href="https://publicrecords-redirect.publicrecords.workers.dev/r/site-store-tracker">Open in Apify Console</a>.</div></noscript></div>
<div id="progress" hidden></div>
<div id="report" hidden></div>
<section class="how-sec"><h2>How it works</h2><p class="sub">Three steps. Your results and your spend stay in your own Apify account.</p>
<div class="how">
<div><b>Sign in with Apify (free)</b><p>Apify is the platform our tools run on. New accounts are free, no credit card, and the free plan includes $5 of usage every month.</p></div>
<div><b>Press Run</b><p>The report runs on your account and you pay per result: see <a href="/ai.html#cost">what a report costs</a>. If Etsy blocks a search, you get the most recent cached results, clearly dated, at the same rate; if there's nothing cached, you pay nothing. The price updates as you change options, and you see “about $X, at most $Y” for the exact number of listings you ask for before you start.</p></div>
<div><b>Read it, download it</b><p>Takeaways, charts and a sortable table appear right here. Download the spreadsheet (CSV), or print / save as PDF. Your runs and data also stay in your Apify account.</p></div>
</div>
<p class="note">Sign-in uses Apify's own OAuth screen; we never see your password. Apify offers one permission level (full account access): this page uses it only to start the report you asked for and read its results. The key stays in this browser tab and is gone when you close it. Remove the approval any time in Apify Console → Settings → API &amp; Integrations.</p></section>"""
    w(BUILDER, page(BUILDER, "Make your own Etsy report: prices, bestsellers, top shops, shop sales | Etsy Pulse",
                    "Type a niche or a few Etsy shops and get a live report: price bands, Bestseller share, top shops, sales pace, CSV. Free Apify sign-in, no code.",
                    body, ctx, builder_hero, scripts=f'<script src="assets/builder.js?v={cut}-b8" defer></script>'))

    # ---- AI page
    w("ai.html", ai_page(ctx, files))
    # ---- COMPARE-1: product vs the market
    w(COMPARE, compare_page(ctx))

    # ---- TR-1: Turkish home
    os.makedirs(os.path.join(out_dir, "tr"), exist_ok=True)
    w(os.path.join("tr", "index.html"), tr_home(ctx, P, D))
    # ---- LANG-1: French home
    os.makedirs(os.path.join(out_dir, "fr"), exist_ok=True)
    w(os.path.join("fr", "index.html"), loc_home(ctx, P, D, "fr"))
    # ---- LANG-2 (Mark t627u): every other page in fr and tr (movers days come from build_daily_movers)
    for lg in ("fr", "tr"):
        lp_ = LOC_PATH[lg]
        w(lp_ + "ai.html", loc_ai(ctx, files, lg))
        w(lp_ + BUILDER, loc_run(ctx, lg))
        w(lp_ + COMPARE, loc_compare(ctx, lg))
        if "rising.html" in pages:
            w(lp_ + "rising.html", loc_rising(ctx, D, files, CL, lg))
        if "niche.html" in pages:
            w(lp_ + "niche.html", loc_niche_page(ctx, N, files, lg))

    # ---- DAILY MOVERS (t613u)
    dm_paths = build_daily_movers(out_dir, ctx)

    # ---- REPORTS-1 (Mark t778u): dated English-only niche report pages + how-we-measure (scripts/report_pages.py)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import report_pages
    rp_paths, rp_lastmod = report_pages.build(out_dir, globals(), meta, ctx, ROOT)

    # ---- SITE-HELD-1 / SITE-PUBLISH-1: R1 also covers the start of a multi-day counter window.
    # Label that older start without replacing the footer when the window's end is current; genuinely stale movers keep
    # the original held-since wording and held-date footer.
    import held_mode
    held_day = D["meta"].get("from_date") or D["day"]
    if (dt.date.fromisoformat(snap) - dt.date.fromisoformat(held_day)).days >= 1:
        _TL = {lg: load_loc(lg) for lg in ("fr", "tr")}
        # Only a multi-day niches window needs current-data qualification. A normal one-day
        # movers window is current and requires no held rewrite at all.
        niche_day = D["meta"].get("niche_from_date")
        current_main = (dt.date.fromisoformat(snap) - dt.date.fromisoformat(D["day"])).days == 0
        main_multi = int(D["meta"].get("window_days") or 1) > 1
        if current_main and main_multi:
            # The whole main table uses a multi-day exact window: label its start locally on every dated window.
            niche_day = None
        elif current_main and niche_day and (dt.date.fromisoformat(snap) - dt.date.fromisoformat(niche_day)).days > 1:
            held_day = niche_day
        elif current_main:
            niche_day = None
        if not current_main or (current_main and (main_multi or (niche_day and (dt.date.fromisoformat(snap) - dt.date.fromisoformat(niche_day)).days > 1))):
            held_pages = held_mode.apply(out_dir, held_day, snap,
                                         lambda iso, lg: short_date(iso, lg, _TL.get(lg)),
                                         lambda iso, lg: iso if lg == "en" else date_loc(iso, _TL[lg]), through_day=D["day"],
                                         current_main_multi=current_main and main_multi, stale=not current_main)
            print(f"held mode: counter window from {held_day} (newest snapshot {snap}); rewrote {len(held_pages)} pages")

    # ---- seo files
    with open(os.path.join(out_dir, "robots.txt"), "w") as fh:
        fh.write(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n")
    with open(os.path.join(out_dir, "sitemap.xml"), "w") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n')
        for lg, lp_, _ in LOCALES:   # LANG-2: every page in every language
            for p in pages:
                if p != "movers/":
                    fh.write(f"  <url><loc>{SITE_URL}{lp_}{'' if p == 'index.html' else p}</loc><lastmod>{snap}</lastmod></url>\n")
        if os.path.isfile(os.path.join(ROOT, "home", "index.html")):
            fh.write(f"  <url><loc>{SITE_URL}home/</loc><lastmod>{snap}</lastmod></url>\n")
        for p in rp_paths:   # REPORTS-1: English only
            fh.write(f"  <url><loc>{SITE_URL}{p}</loc><lastmod>{rp_lastmod[p]}</lastmod></url>\n")
        for p in dm_paths:
            fh.write(f"  <url><loc>{SITE_URL}{p}</loc><lastmod>{p.strip('/').split('/')[-1] if p[-11:-1].count('-') == 2 else dm_days()[-1]}</lastmod></url>\n")
        fh.write("</urlset>\n")
    open(os.path.join(out_dir, ".nojekyll"), "w").close()
    report = {"cut": cut, "snapshot": snap, "pages": pages, "locales": {lg: [lp_ + ("" if p == "index.html" else p) for p in pages] for lg, lp_, _ in LOCALES if lp_}, "og": og_ok,
              "rows": {"movers": len(D["movers"]), "niches": len(D["niches"]), "rising": len(D["rising"]),
                       "niche_keywords": len([x for x in (N["rows"] if N else []) if (x.get("listings") or 0) >= 20])},
              "public_max_rows": PUBLIC_N, "daily_movers": dm_paths,
              "custom_links": {"movers": unesc_link(CL["movers"]), "rising": unesc_link(CL["rising"]),
                               "categories": {k: unesc_link(v) for k, v in CL["categories"].items()},
                               "niche": {x["keyword"]: html.unescape(niche_link(x["keyword"], "site-niche-top50")) for x in (N["rows"] if N else [])
                                         if (x.get("listings") or 0) >= 20}}}
    with open(os.path.join(out_dir, "build.json"), "w") as fh:
        json.dump(report, fh, indent=2)
    check_public(out_dir, meta)
    check_tr(out_dir, cta(ctx), D)
    check_loc(out_dir, cta(ctx), D, "fr")
    check_exact(out_dir, D)
    check_movers(out_dir, cta(ctx))
    check_lang(out_dir)
    report_pages.check_reports(out_dir, rp_paths, SITE_URL)
    import held_check   # SITE-HELD-1: same check the keepalive runs on the live site
    _hb = [b_ for lg_, lp_ in held_check.LANGS.items() for p_ in held_check.PAGES
           for b_ in held_check.check_page(lp_ + p_ or "/", open(os.path.join(out_dir, lp_ + p_ + ("index.html" if p_ in ("", "movers/") else "")), encoding="utf-8").read(),
                                          lg_, dt.date.fromisoformat(snap))]
    if _hb:
        raise SystemExit("held check failed (SITE-HELD-1):\n  " + "\n  ".join(_hb))
    print("held check ok: / /movers/ /rising.html x en/fr/tr")
    for lg in ("fr", "tr"):
        check_loc_pages(out_dir, lg)
    print(json.dumps(report))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "_site"))
    build(ap.parse_args().out)
