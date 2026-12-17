import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urljoin, urlparse

import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(
    page_title="Competitor Page Comparison",
    page_icon="⚔️",
    layout="wide",
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

HEADER_BG = "#0369a1"
HEADER_SUB = "#f59e0b"
ACCENT = "#0d9488"

COL = {
    "PASS": ("#059669", "#d1fae5"),
    "WARN": ("#d97706", "#fef3c7"),
    "FAIL": ("#e11d48", "#ffe4e6"),
}

STOP = set(
    "a an and are as at be but by for from has have how i if in into is it its of on or our that the their "
    "them then there these they this to was we were what when where which who will with you your can do does not no so than "
    "too very more most also just about over under up out all any each other such per via get".split()
)
GENERIC = {
    "conclusion", "related", "comments", "share", "menu", "contents", "navigation",
    "subscribe", "newsletter", "search", "categories", "tags", "follow", "reply",
    "recent", "popular", "posts",
}


def clean(text):
    return " ".join((text or "").split())


def short_site(url):
    host = urlparse(url).netloc or url
    return host[4:] if host.startswith("www.") else host


def tokens(text):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'-]+", (text or "").lower()) if len(w) > 2 and w not in STOP]


def phrases(text, min_count):
    words = re.findall(r"[a-z0-9][a-z0-9'-]*", (text or "").lower())
    c = Counter()
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            g = words[i : i + n]
            if g[0] in STOP or g[-1] in STOP or any(len(w) < 3 for w in (g[0], g[-1])):
                continue
            c[" ".join(g)] += 1
    return Counter({k: v for k, v in c.items() if v >= min_count})


def dedupe(counter, limit):
    kept = []
    for k, v in sorted(counter.items(), key=lambda x: (-len(x[0].split()), -x[1]))[:400]:
        if any(k in big and v <= bv * 1.25 for big, bv in kept):
            continue
        kept.append((k, v))
    return sorted(kept, key=lambda x: -x[1])[:limit]


def fetch_profile(url):
    r = requests.get(url, headers=HEADERS, timeout=20)
    if r.status_code != 200:
        raise ValueError(f"{url} returned status code {r.status_code}")
    soup = BeautifulSoup(r.text, "html.parser")
    final = r.url
    p = {"url": final, "time": r.elapsed.total_seconds()}
    p["title"] = clean(soup.title.get_text()) if soup.title else ""
    md = soup.find("meta", attrs={"name": "description"})
    p["desc"] = clean(md.get("content", "")) if md else ""
    p["h1"] = [clean(h.get_text(" ")) for h in soup.find_all("h1")]

    types = set()

    def walk(n):
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            ty = n.get("@type")
            for x in (ty if isinstance(ty, list) else [ty]):
                if isinstance(x, str):
                    types.add(x)
            for v in n.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            raw = sc.string or sc.get_text() or ""
            if raw.strip():
                walk(json.loads(raw))
        except Exception:
            pass

    p["schema"] = types
    p["video"] = bool(soup.find("video") or soup.find("iframe", src=re.compile(r"youtube|youtu\.be|vimeo", re.I)))
    p["toc"] = bool(
        soup.find(id=re.compile(r"toc|table-of-contents", re.I))
        or soup.find(class_=re.compile(r"toc|table-of-contents", re.I))
    )
    heads = [clean(h.get_text(" ")) for h in soup.find_all(["h2", "h3"])]
    p["faq"] = "FAQPage" in types or any(re.search(r"\bfaq|frequently asked", h, re.I) for h in heads)
    p["author"] = bool(
        soup.find("meta", attrs={"name": "author"})
        or soup.find(attrs={"rel": "author"})
        or soup.find(class_=re.compile(r"author|byline", re.I))
    )
    p["date"] = bool(
        soup.find("time", attrs={"datetime": True})
        or soup.find("meta", attrs={"property": "article:published_time"})
    )

    for t_ in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form"]):
        t_.decompose()

    root = soup.find("main") or soup.find("article") or soup.body or soup
    p["h2"] = [clean(h.get_text(" ")) for h in root.find_all("h2")]
    p["h3"] = [clean(h.get_text(" ")) for h in root.find_all("h3")]
    imgs = root.find_all("img")
    p["images"] = len(imgs)
    p["alt"] = sum(1 for i in imgs if (i.get("alt") or "").strip())
    p["tables"] = len(root.find_all("table"))
    p["lists"] = len(root.find_all(["ul", "ol"]))

    host = urlparse(final).netloc
    internal = external = 0
    for a in root.find_all("a", href=True):
        pu = urlparse(urljoin(final, a["href"]))
        if pu.scheme in ("http", "https"):
            if pu.netloc == host:
                internal += 1
            else:
                external += 1
    p["internal"], p["external"] = internal, external
    p["text"] = root.get_text(" ", strip=True)
    p["words"] = len(p["text"].split())
    return p


def compare(you, comp, kw):
    kw = (kw or "").strip().lower()
    y, c = you, comp
    rows = []
    more = lambda n, word: f"{n} more {word}{'' if n == 1 else 's'}"

    def add(label, a, b, verdict, tier, why, fix=""):
        rows.append({
            "label": label, "you": a, "comp": b, "verdict": verdict,
            "tier": tier, "why": why, "fix": fix if verdict in ("gap", "todo") else "",
        })

    def num(label, a, b, tier, why, fix, less=False, fmt=lambda x: f"{x:g}"):
        if less:
            v = "gap" if a > b * 1.5 and a > 1 else ("ahead" if b > a * 1.5 and b > 1 else "ok")
        else:
            v = "gap" if b > 0 and a < b * 0.8 else ("ahead" if a > b * 1.25 and a > 0 else "ok")
        add(label, fmt(a), fmt(b), v, tier, why, fix)

    def flag(label, a, b, tier, why, fix, todo=False):
        v = "gap" if (b and not a) else "ahead" if (a and not b) else ("todo" if todo and not a else "ok")
        add(label, "Yes" if a else "No", "Yes" if b else "No", v, tier, why, fix)

    if kw:
        K = f'"{kw}"'
        has = lambda text: kw in (text or "").lower()
        flag("Keyword in the title", has(y["title"]), has(c["title"]), 1,
             "Google reads the title first to understand what the page is about.",
             f"Put {K} in your page title, as close to the start as you can.", True)
        flag("Keyword in the H1 (main heading)", any(has(h) for h in y["h1"]), any(has(h) for h in c["h1"]), 1,
             "The H1 is the main headline. It should clearly say what the page is about.",
             f"Use {K} in your H1 heading.", True)
        flag("Keyword in the meta description", has(y["desc"]), has(c["desc"]), 1,
             "This is the short text under your link in Google. Matching words turn bold, which gets more clicks.",
             f"Write a meta description of 70-155 characters that includes {K}.", True)
        first = lambda p_: has(" ".join(p_["text"].split()[:100]))
        flag("Keyword in the first 100 words", first(y), first(c), 1,
             "Mentioning the topic early shows readers and Google that the page answers their search.",
             f"Mention {K} in the first two sentences of the page.", True)
        hk = lambda p_: sum(has(h) for h in p_["h2"] + p_["h3"])
        flag("Keyword in sub-headings (H2 / H3)", hk(y) > 0, hk(c) > 0, 1,
             "Sub-headings that include the topic show the page covers it in depth.",
             f"Use {K} or a close variation in 1-2 sub-headings.", True)
        ua, ub = y["text"].lower().count(kw), c["text"].lower().count(kw)
        num("Times the keyword is used in the text", ua, ub, 1,
            "Using the keyword naturally a few times shows it is the main topic. Too many times looks spammy.",
            f"Use {K} a little more, but naturally (competitor: {ub} times, you: {ua}).")

    num("Content length (words)", y["words"], c["words"], 1,
        "Longer pages usually answer more questions, so they can rank for more searches.",
        f"The competitor has {c['words']} words and you have {y['words']}. Add about "
        f"{max(c['words'] - y['words'], 0)} words of useful detail (examples, steps, FAQs), not filler.")
    num("Links to your other pages (internal)", y["internal"], c["internal"], 1,
        "Links to your own related pages share strength with them and keep visitors reading.",
        f"Add about {more(max(c['internal'] - y['internal'], 0), 'link')} inside the content to your related pages, with clear link text.")
    num("Links to outside sources (external)", y["external"], c["external"], 1,
        "Linking to trusted sources shows your content is researched and reliable.",
        f"The competitor links to {c['external']} outside source{'' if c['external'] == 1 else 's'}, you link to {y['external']}. "
        "Add 2-3 links to trusted sites, such as official or government pages.")

    num("Sections (H2 headings)", len(y["h2"]), len(c["h2"]), 2,
        "Sections make the page easy to scan and cover more sub-topics.",
        f"Add about {more(max(len(c['h2']) - len(y['h2']), 0), 'section')} (H2) for sub-topics people search for.")
    num("Sub-sections (H3 headings)", len(y["h3"]), len(c["h3"]), 2,
        "Smaller parts inside a section show extra depth.",
        f"Split long sections with about {more(max(len(c['h3']) - len(y['h3']), 0), 'H3 heading')}.")
    flag("FAQ section or FAQ schema", y["faq"], c["faq"], 2,
         "Real questions with short answers can appear as rich results in Google.",
         "Add an FAQ section with 4-6 real questions, and mark it up with FAQPage schema.")
    miss = c["schema"] - y["schema"]
    add("Schema markup (structured data)", ", ".join(sorted(y["schema"])) or "None",
        ", ".join(sorted(c["schema"])) or "None",
        "gap" if miss else ("ahead" if y["schema"] - c["schema"] else "ok"), 2,
        "Schema is hidden code that tells Google exactly what the page is (article, FAQ, product...).",
        "Add schema for: " + ", ".join(sorted(miss)) + ". An SEO plugin can do this for you.")
    num("Images", y["images"], c["images"], 2,
        "Relevant pictures, charts and screenshots keep people on the page longer.",
        f"Add about {more(max(c['images'] - y['images'], 0), 'relevant image')}, charts or screenshots.")
    num("Images with alt text", y["alt"], c["alt"], 2,
        "Alt text describes an image to Google and to people using screen readers.",
        "Give every image a short alt text that describes it (use the topic where it fits).")
    num("Tables", y["tables"], c["tables"], 2,
        "Tables make comparisons easy to read and can win a spot in Google's answer boxes.",
        "Add a simple comparison or summary table.")
    num("Bullet / numbered lists", y["lists"], c["lists"], 2,
        "Lists are easy to read and are often copied into Google's answer boxes.",
        f"Turn key points into bullet or numbered lists (competitor: {c['lists']}, you: {y['lists']}).")

    flag("Video on the page", y["video"], c["video"], 3, "A video can keep visitors on the page longer.",
         "Embed one helpful video, even a short explainer.")
    flag("Table of contents", y["toc"], c["toc"], 3, "Jump links help readers move around long pages.",
         "Add a clickable table of contents near the top.")
    flag("Author shown", y["author"], c["author"], 3, "A named author makes the page feel more trustworthy.",
         "Show the author's name with a short bio.")
    flag("Publish date shown", y["date"], c["date"], 3, "A date shows the information is fresh.",
         "Show the publish date and the last updated date.")
    tl, ml = len(y["title"]), len(y["desc"])
    add("Title length", f"{tl} chars", f"{len(c['title'])} chars", "ok" if 30 <= tl <= 60 else "todo", 3,
        "Google shows about 60 characters of a title. The rest is cut off.",
        f"Your title has {tl} characters. Rewrite it to 30-60 characters.")
    add("Meta description length", f"{ml} chars", f"{len(c['desc'])} chars", "ok" if 70 <= ml <= 155 else "todo", 3,
        "Google shows about 155 characters of the description. The rest is cut off.",
        f"Your description has {ml} characters. Rewrite it to 70-155 characters.")
    num("Server response time", round(y["time"], 2), round(c["time"], 2), 3,
        "Fast pages feel better to visitors and are easier for Google to crawl.",
        f"Your page is slower ({y['time']:.2f} s vs {c['time']:.2f} s). Check hosting, caching and image sizes.",
        less=True, fmt=lambda x: f"{x:.2f} s")

    wt = {1: 3, 2: 2, 3: 1}
    total_w = sum(wt[r["tier"]] for r in rows)
    pct = round(100 * sum(wt[r["tier"]] for r in rows if r["verdict"] != "gap") / total_w) if total_w else 0
    gaps = [r for r in rows if r["verdict"] == "gap"]
    todos = [r for r in rows if r["verdict"] == "todo"]
    ahead = sum(1 for r in rows if r["verdict"] == "ahead")

    your_tokens = set(tokens(y["text"] + " " + " ".join(y["h2"] + y["h3"])))
    missing_topics, seen = [], set()
    for h in c["h2"] + c["h3"]:
        toks = set(tokens(h))
        if not toks or toks & GENERIC or len(h) > 120 or h.lower() in seen:
            continue
        seen.add(h.lower())
        if sum(1 for w in toks if w in your_tokens) / len(toks) < 0.6:
            missing_topics.append(h)

    need = 3 if c["words"] > 800 else 2
    your_low = y["text"].lower()
    cphr = phrases(c["text"], need)
    top_phr = dedupe(cphr, 80)
    missing_terms = [(k, v) for k, v in top_phr if k not in your_low][:15]
    head = " ".join(c["h1"] + [c["title"], c["desc"], unquote(urlparse(c["url"]).path).replace("-", " ")])
    target = [k for k, _ in phrases(head + " " + head, 2).most_common(8)]
    body_top = [f"{k} ({v}x)" for k, v in top_phr[:10]]

    fixes = [f"{r['label']}: {r['fix']}" for r in sorted(gaps, key=lambda r: r["tier"])]
    if missing_topics:
        pos = sum(1 for r in gaps if r["tier"] == 1)
        fixes.insert(pos, "Missing topics: add a short section about " + "; ".join(missing_topics[:5]) + ".")
    fixes += [f"{r['label']}: {r['fix']}" for r in todos]
    fixes = [f"{i}.  {f}" for i, f in enumerate(fixes[:8], 1)] or [
        "Nothing urgent. Your page already matches the competitor on every tracked point."
    ]

    n_tier = lambda t_: sum(1 for r in gaps if r["tier"] == t_)
    if pct >= 80:
        verdict = f"Good news. Your page already matches the competitor on {pct}% of what matters."
    elif pct >= 50:
        verdict = f"Your page matches the competitor on {pct}% of what matters. Fix the items below to catch up."
    else:
        verdict = f"Your page is behind. It matches the competitor on only {pct}% of what matters. Start with High Impact."

    F, W, P = COL["FAIL"], COL["WARN"], COL["PASS"]
    tiers = {
        1: ("HIGH IMPACT", "These affect your ranking the most. Fix these first.", F[0]),
        2: ("MEDIUM IMPACT", "Worth doing after the high-impact items.", W[0]),
        3: ("LOW IMPACT", "Small extras. Do these last.", "#64748b"),
    }
    sections = [
        {
            "kind": "hero", "pct": pct, "text": verdict,
            "chips": [
                ("high-impact gaps", n_tier(1), F[0], F[1]),
                ("medium gaps", n_tier(2), W[0], W[1]),
                ("low gaps", n_tier(3), "#475569", "#e2e8f0"),
                ("you are ahead", ahead, P[0], P[1]),
            ],
        },
        {
            "kind": "list", "title": "FIX THESE FIRST",
            "sub": "Your to-do list, most important first.",
            "items": fixes, "accent": W[0], "plain": True,
        },
    ]
    for t_, (title, sub, accent) in tiers.items():
        sec = {"kind": "tier", "title": title, "sub": sub, "accent": accent,
               "rows": [r for r in rows if r["tier"] == t_]}
        if t_ == 1 and not kw:
            sec["note"] = "Tip: type a target keyword above and click Compare again to unlock the keyword checks."
        sections.append(sec)

    sections += [
        {
            "kind": "list", "title": "TOPICS YOUR COMPETITOR COVERS (AND YOU DON'T)",
            "sub": "Add a short section about each of these.",
            "items": missing_topics[:20] or ["None found. Your page covers all their headings."],
        },
        {
            "kind": "list", "title": "WORDS AND PHRASES THEY REPEAT (YOU NEVER USE THEM)",
            "sub": "Use these naturally, only where they make sense.",
            "items": [f"{k}  (they use it {v} times)" for k, v in missing_terms] or ["None found."],
        },
        {
            "kind": "list", "title": "WHAT THEY SEEM TO TARGET",
            "sub": "A guess from their title, headings and repeated phrases. Real ranking data is not available here.",
            "items": (["From title / H1 / URL: " + ", ".join(target)] if target else [])
            + (["Repeated in the text: " + ", ".join(body_top)] if body_top else [])
            or ["Not enough text to tell."],
        },
    ]
    return sections


def report_text(you_url, comp_url, sections):
    tag = {"gap": "  [GAP]", "todo": "  [TO DO]", "ahead": "  [AHEAD]"}
    lines = [
        "COMPETITOR COMPARISON REPORT", "",
        f"Your page ({short_site(you_url)}): {you_url}",
        f"Competitor ({short_site(comp_url)}): {comp_url}",
    ]
    for s in sections:
        if s["kind"] == "hero":
            lines += ["", f"MATCH SCORE: {s['pct']}%", s["text"]]
        elif s["kind"] == "list":
            lines += ["", s["title"]] + [i if s.get("plain") else f"- {i}" for i in s["items"]]
        else:
            lines += ["", f"{s['title']} - {s['sub']}"]
            for r in s["rows"]:
                lines.append(
                    f"- {r['label']}: you ({short_site(you_url)}) {r['you']} | "
                    f"competitor ({short_site(comp_url)}) {r['comp']}{tag.get(r['verdict'], '')}"
                )
                if r["fix"]:
                    lines.append(f"  What to do: {r['fix']}")
    lines += ["", "Generated with Competitor Page Comparison"]
    return "\n".join(lines)


st.markdown(
    f"""
    <div style="background:{HEADER_BG};padding:18px 24px;border-radius:10px 10px 0 0;">
        <div style="color:#ffffff;font-size:28px;font-weight:800;line-height:1.2;">Competitor Page Comparison</div>
        <div style="color:#fef3c7;font-size:13px;font-weight:600;margin-top:4px;">See what the page that outranks you has, and you don't</div>
    </div>
    <div style="background:{HEADER_SUB};height:4px;border-radius:0 0 10px 10px;margin-bottom:16px;"></div>
    """,
    unsafe_allow_html=True,
)

if "cmp_sections" not in st.session_state:
    st.session_state.cmp_sections = []
if "cmp_urls" not in st.session_state:
    st.session_state.cmp_urls = ("", "")
if "only_gaps" not in st.session_state:
    st.session_state.only_gaps = False

c_form, c_btns = st.columns([5, 1.3])
with c_form:
    you_in = st.text_input("Your page URL:", placeholder="https://yoursite.com/your-page")
    comp_in = st.text_input("Competitor's ranking page URL:", placeholder="https://competitor.com/ranking-page")
    kw_in = st.text_input("Target keyword (optional):", placeholder="e.g. dubai mainland company formation")
with c_btns:
    st.write("")
    run_cmp = st.button("Compare", type="primary", use_container_width=True)
    if st.session_state.cmp_sections:
        st.download_button(
            "Download Report",
            data=report_text(*st.session_state.cmp_urls, st.session_state.cmp_sections),
            file_name="competitor-comparison-report.txt",
            mime="text/plain",
            use_container_width=True,
        )

if run_cmp:
    you, comp, kw = you_in.strip(), comp_in.strip(), kw_in.strip()
    if not you or not comp:
        st.error("Please enter both URLs.")
    else:
        fix_url = lambda u: u if u.startswith(("http://", "https://")) else "https://" + u
        you, comp = fix_url(you), fix_url(comp)
        with st.spinner("Reading both pages, please wait..."):
            try:
                with ThreadPoolExecutor(max_workers=2) as ex:
                    f1 = ex.submit(fetch_profile, you)
                    f2 = ex.submit(fetch_profile, comp)
                    p1, p2 = f1.result(), f2.result()
                st.session_state.cmp_urls = (you, comp)
                st.session_state.cmp_sections = compare(p1, p2, kw)
                st.rerun()
            except Exception as e:
                st.error(f"Could not read a page: {e}")

if not st.session_state.cmp_sections:
    st.info("Enter your page and the competitor page that ranks above you, then click Compare.")
else:
    f1, f2, _ = st.columns([1.4, 1.4, 7.2])
    with f1:
        if st.button("Everything", type="primary" if not st.session_state.only_gaps else "secondary", use_container_width=True):
            st.session_state.only_gaps = False
            st.rerun()
    with f2:
        if st.button("Only gaps", type="primary" if st.session_state.only_gaps else "secondary", use_container_width=True):
            st.session_state.only_gaps = True
            st.rerun()

    you_url, comp_url = st.session_state.cmp_urls
    you_site, comp_site = short_site(you_url), short_site(comp_url)
    st.write(f"**YOU ({you_site}):** {you_url}  |  **COMPETITOR ({comp_site}):** {comp_url}")

    for s in st.session_state.cmp_sections:
        if s["kind"] == "hero":
            st.markdown(f"### Match Score: {s['pct']}%")
            st.write(s["text"])
            cols = st.columns(len(s["chips"]))
            for idx, (label, n, main, light) in enumerate(s["chips"]):
                with cols[idx]:
                    st.metric(label, n)

        elif s["kind"] == "list":
            with st.container(border=True):
                st.markdown(f"**{s['title']}**")
                if s.get("sub"):
                    st.caption(s["sub"])
                for it in s["items"]:
                    st.write(it if s.get("plain") else f"- {it}")

        else:
            rows = [r for r in s["rows"] if not st.session_state.only_gaps or r["verdict"] in ("gap", "todo")]
            with st.container(border=True):
                st.markdown(f"**{s['title']}**")
                st.caption(s["sub"])
                if s.get("note"):
                    st.warning(s["note"])
                if not rows:
                    st.success("No gaps in this group. Nice.")
                for r in rows:
                    v = r["verdict"]
                    tag = {"gap": "GAP", "todo": "TO DO", "ahead": "AHEAD"}.get(v, "OK")
                    c_a, c_b, c_c, c_d = st.columns([4.5, 1.8, 1.8, 1.2])
                    with c_a:
                        st.markdown(f"**{r['label']}**")
                        st.caption(r["why"])
                    with c_b:
                        st.caption(f"YOU ({you_site})")
                        st.markdown(f"**{r['you']}**")
                    with c_c:
                        st.caption(f"COMPETITOR ({comp_site})")
                        st.markdown(f"**{r['comp']}**")
                    with c_d:
                        st.markdown(f"**[{tag}]**")
                    if r["fix"]:
                        st.info(f"What to do: {r['fix']}")
