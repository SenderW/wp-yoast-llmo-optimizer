#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WP Yoast + LLMO Optimizer

Processes published WordPress posts in batches via REST and cooperates with Yoast SEO:
- Generates a short, coherent SEO keyword (keeps proper nouns intact)
- Generates an SEO title (50 to 60 chars) and a meta description (<= 152 chars)
- Ensures the keyword appears in title and meta
- Updates featured image ALT text to the keyword (both alt_text and _wp_attachment_image_alt)
- Skips posts without a featured image
- Works only on published posts
- Remembers processed post IDs to avoid repeats
- Interactive run-size selector:
  a = all, no pauses
  1 = exactly one new post
  100 = batches of 100 with confirmation between batches (Enter, P, Q)

Environment variables
- WP_BASE            required, WordPress base URL, e.g. https://example.com
- WP_USER            required, WordPress username for Application Password
- WP_APP_PASSWORD    required, WordPress Application Password
- DEEPSEEK_API_KEY   required, DeepSeek API key
- DEEPSEEK_BASE      optional, default https://api.deepseek.com
- TARGET_LANG        optional, default language for outputs, e.g. "de"
- BATCH_SIZE         optional, default 100
- SITE_CONTEXT       optional, short site context used in prompts
- PROCESSED_LOG      optional, file path for processed post IDs

Usage
    python wp_yoast_llmo_optimizer.py --lang de --context "Information site about global cheese varieties for cheese lovers."
"""

import os
import re
import sys
import json
import time
import base64
import argparse
from typing import Dict, Any, Tuple

import requests
from requests.adapters import HTTPAdapter
try:
    from urllib3.util.retry import Retry
except Exception:
    from requests.packages.urllib3.util.retry import Retry  # type: ignore

# Colors
BLUE = "\033[94m"
RED = "\033[91m"
GREEN = "\033[32m"
GRAY = "\033[90m"
YELLOW = "\033[93m"
RESET = "\033[0m"

def blue(s: str) -> str: return f"{BLUE}{s}{RESET}"
def green(s: str) -> str: return f"{GREEN}{s}{RESET}"
def gray(s: str) -> str: return f"{GRAY}{s}{RESET}"
def info(s: str): print(blue(s))
def ok(s: str): print(green(s))
def warn(s: str): print(f"{YELLOW}{s}{RESET}")
def err(s: str): print(f"{RED}{s}{RESET}", file=sys.stderr)

# Env
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE = os.getenv("DEEPSEEK_BASE", "https://api.deepseek.com").strip()
WP_BASE = os.getenv("WP_BASE", "").strip()
WP_USER = os.getenv("WP_USER", "").strip()
WP_APP_PASSWORD = os.getenv("WP_APP_PASSWORD", "").strip()

if not all([DEEPSEEK_API_KEY, WP_BASE, WP_USER, WP_APP_PASSWORD]):
    err("Missing env vars: DEEPSEEK_API_KEY, WP_BASE, WP_USER, WP_APP_PASSWORD")
    sys.exit(1)

WP_POSTS_URL = f"{WP_BASE.rstrip('/')}/wp-json/wp/v2/posts"
WP_MEDIA_URL = f"{WP_BASE.rstrip('/')}/wp-json/wp/v2/media"

DEFAULT_BATCH = int(os.getenv("BATCH_SIZE", "100"))
MAX_META = 152
MIN_TITLE = 50
MAX_TITLE = 60

PROCESSED_LOG = os.getenv("PROCESSED_LOG", "processed_post_ids.txt")

# HTTP
def make_session() -> requests.Session:
    s = requests.Session()
    retries = Retry(total=5, backoff_factor=0.6, status_forcelist=[429, 500, 502, 503, 504],
                    allowed_methods=frozenset(["GET", "POST"]))
    s.mount("https://", HTTPAdapter(max_retries=retries))
    s.mount("http://", HTTPAdapter(max_retries=retries))
    s.headers.update({
        "Authorization": "Basic " + base64.b64encode(f"{WP_USER}:{WP_APP_PASSWORD}".encode()).decode()
    })
    return s

# Utils
def sanitize_text(v: str) -> str:
    v = v or ""
    v = re.sub(r'[|\\"“”‘’]+', "", v)
    v = re.sub(r"\s+", " ", v).strip()
    return v

def clamp_len(v: str, maxlen: int) -> str:
    if len(v) <= maxlen:
        return v
    cut = v[:maxlen+1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")].rstrip()
    return cut[:maxlen].rstrip()

# DeepSeek
def deepseek_chat_json(system_prompt: str, user_prompt: str,
                       temperature: float = 0.2, timeout: int = 60) -> Dict[str, Any]:
    url = f"{DEEPSEEK_BASE}/v1/chat/completions"
    payload = {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature
    }
    headers = {"Authorization": f"Bearer {DEEPSEEK_API_KEY}", "Content-Type": "application/json"}
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    content = (data["choices"][0]["message"]["content"] or "").strip()
    content = content.strip().strip("`").strip()
    if content.lower().startswith("json"):
        content = content[4:].strip()
    return json.loads(content)

def generate_keyword_and_title(title: str, content_html: str,
                               target_lang: str, site_context: str) -> Tuple[str, str]:
    context = site_context.strip() or "Information site about global cheese varieties for cheese lovers."
    system_prompt = (
        "You are an SEO assistant. Always answer strictly in the TARGET_LANGUAGE. "
        "Site context: " + context + " "
        "Task: infer one primary SEO keyword or short keyphrase from the post title and content "
        "(prefer 1 to 2 words, max 3, meaningful and search oriented; RECOGNIZE and PRESERVE proper nouns and dish names exactly as written, do not translate them). "
        "Then create an SEO title 50 to 60 characters long. Return JSON only with keys 'keyword' and 'seo_title'."
    )
    user_payload = {
        "TARGET_LANGUAGE": target_lang or "",
        "post_title": title,
        "post_content_excerpt": re.sub(r"<[^>]+>", " ", content_html or "")[:4000]
    }
    user_prompt = json.dumps({
        "schema": {"keyword":"string","seo_title":"string"},
        "constraints": {"keyword_max_words": 3, "prefer_short_keyword": True,
                        "title_min": MIN_TITLE, "title_max": MAX_TITLE},
        "TARGET_LANGUAGE": user_payload["TARGET_LANGUAGE"],
        "post_title": user_payload["post_title"],
        "post_content_excerpt": user_payload["post_content_excerpt"]
    }, ensure_ascii=False)
    data = deepseek_chat_json(system_prompt, user_prompt, temperature=0.1, timeout=60)
    kw = sanitize_text(str(data.get("keyword", "")))
    ti = sanitize_text(str(data.get("seo_title", "")))
    if len(ti) < MIN_TITLE or len(ti) > MAX_TITLE:
        ti = clamp_len(ti, MAX_TITLE)
        if len(ti) < MIN_TITLE:
            base = sanitize_text(title)
            ti = clamp_len(base, MAX_TITLE - 2)
    return kw, ti

def generate_meta_with_prompt(post_title: str, post_content: str,
                              target_lang: str, keyword: str) -> str:
    sys_prompt = "You are an SEO assistant. Always answer strictly in the TARGET_LANGUAGE and return JSON only. Preserve proper nouns and named dishes exactly as written; do not translate them."
    tpl = (
        "Create a Yoast meta description for the post {post_title} with the content {post_content} "
        "in the target language {target_language} with a maximum length of 152 characters, "
        "SEO-optimized for the keyword {keyword} which must appear exactly as given. "
        "Use only complete and correct sentences. You may be shorter but never longer than 152 characters."
    )
    filled = tpl.format(
        post_title=post_title,
        post_content=re.sub(r"<[^>]+>", " ", post_content or "")[:4000],
        target_language=(target_lang or ""),
        keyword=keyword
    )
    user_prompt = json.dumps({"instruction": filled, "return": {"meta_description":"string"}}, ensure_ascii=False)
    data = deepseek_chat_json(sys_prompt, user_prompt, temperature=0.1, timeout=60)
    md = sanitize_text(str(data.get("meta_description", "")))
    return md

# Keyword coherence
PREPOSITIONS = {"sa","na","od","do","za","u","o","po","s","z","i","y",
                "de","di","da","del","della","du","des","of","in","on","at","to","la","le","lo","von","aus"}

def coherent_keyword(kw: str, title: str) -> str:
    kw = sanitize_text(kw)
    if any(ord(ch) > 127 for ch in kw):
        return kw
    words = kw.split()
    if len(words) <= 2:
        return kw
    if len(words) == 3 and (words[1].lower() in PREPOSITIONS or len(words[1]) <= 2):
        return " ".join(words[:3])
    if kw and kw.lower() in sanitize_text(title).lower():
        return " ".join(words[:3])
    return " ".join(words[:2])

def ensure_keyword_in_title(keyword: str, title: str) -> str:
    t = title
    kw = keyword.strip()
    if kw and kw.lower() not in t.lower():
        t = clamp_len(f"{kw} {t}", MAX_TITLE)
    return clamp_len(re.sub(r"\s+", " ", t).strip(), MAX_TITLE)

def finalize_meta(meta: str, keyword: str) -> str:
    m = meta.strip()
    if keyword and keyword.lower() not in m.lower():
        if len(m) + 2 + len(keyword) <= MAX_META:
            m = f"{keyword}: {m}"
        else:
            parts = m.split(" ")
            if parts:
                parts[0] = keyword
                m = " ".join(parts)
    if len(m) > MAX_META:
        cutoff = m[:MAX_META+1]
        idx = max(cutoff.rfind(". "), cutoff.rfind("! "), cutoff.rfind("? "))
        if idx != -1:
            m = cutoff[:idx+1].rstrip()
        else:
            m = clamp_len(m, MAX_META)
    if not m.endswith((".", "!", "?")):
        if len(m) + 1 <= MAX_META:
            m = m.rstrip(".!?:;,") + "."
        else:
            m = m[:MAX_META-1].rstrip() + "."
    return sanitize_text(m)

# WP helpers
def wp_get_media_alt(sess: requests.Session, media_id: int) -> str:
    try:
        r = sess.get(f"{WP_MEDIA_URL}/{media_id}", params={"_fields":"id,alt_text,source_url"}, timeout=30)
        if r.status_code == 200:
            j = r.json()
            return j.get("alt_text") or ""
    except Exception:
        pass
    return ""

def wp_update_media_alt(sess: requests.Session, media_id: int, alt_text: str) -> bool:
    try:
        payload = {"alt_text": alt_text, "meta": {"_wp_attachment_image_alt": alt_text}}
        r = sess.post(f"{WP_MEDIA_URL}/{media_id}", json=payload, timeout=30)
        if r.status_code in (200, 201):
            return True
        r2 = sess.post(f"{WP_MEDIA_URL}/{media_id}", json={"meta": {"_wp_attachment_image_alt": alt_text}}, timeout=30)
        return r2.status_code in (200, 201)
    except Exception:
        return False

def wp_update_yoast(sess: requests.Session, post_id: int, focuskw: str, metadesc: str, seotitle: str) -> bool:
    metadesc = finalize_meta(metadesc, focuskw)
    seotitle = clamp_len(seotitle, MAX_TITLE)
    payload = {"meta": {
        "_yoast_wpseo_focuskw": focuskw,
        "_yoast_wpseo_metadesc": metadesc,
        "_yoast_wpseo_title": seotitle
    }}
    r = sess.post(f"{WP_POSTS_URL}/{post_id}", json=payload, timeout=60)
    return r.status_code in (200, 201)

def get_existing_meta(obj: Dict[str, Any]) -> Dict[str, Any]:
    meta = obj.get("meta") or {}
    if not isinstance(meta, dict):
        return {}
    return {
        "_yoast_wpseo_focuskw": meta.get("_yoast_wpseo_focuskw") or "",
        "_yoast_wpseo_metadesc": meta.get("_yoast_wpseo_metadesc") or "",
        "_yoast_wpseo_title": meta.get("_yoast_wpseo_title") or "",
    }

# Persistence
def load_processed_ids() -> set:
    s = set()
    try:
        if os.path.exists(PROCESSED_LOG):
            with open(PROCESSED_LOG, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.isdigit():
                        s.add(int(line))
    except Exception:
        pass
    return s

def append_processed_id(post_id: int) -> None:
    try:
        with open(PROCESSED_LOG, "a", encoding="utf-8") as f:
            f.write(str(post_id) + "\n")
    except Exception:
        pass

# Batch control
def confirm_continue(timeout_sec: int = 30) -> str:
    prompt = f"Continue with the next {DEFAULT_BATCH}? Press Enter, P to pause, Q to quit, or wait {timeout_sec}s..."
    print(blue(prompt))
    try:
        if os.name == "nt":
            import msvcrt
            start = time.time()
            while time.time() - start < timeout_sec:
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    if ch in ("\r", "\n"):
                        return "continue"
                    if ch.lower() == "p":
                        print(blue("Paused. Press Enter to continue..."))
                        while True:
                            if msvcrt.kbhit() and msvcrt.getwch() in ("\r", "\n"):
                                return "continue"
                            time.sleep(0.1)
                    if ch.lower() == "q":
                        return "quit"
                time.sleep(0.1)
            return "continue"
        else:
            import select
            rlist, _, _ = select.select([sys.stdin], [], [], timeout_sec)
            if rlist:
                line = sys.stdin.readline().strip()
                if not line:
                    return "continue"
                if line.lower().startswith("p"):
                    print(blue("Paused. Press Enter to continue..."))
                    _ = sys.stdin.readline()
                    return "continue"
                if line.lower().startswith("q"):
                    return "quit"
                return "continue"
            else:
                return "continue"
    except Exception:
        return "continue"

# Main loop
def process_all(sess: requests.Session, per_page: int, target_lang: str, site_context: str,
                target_count: int | None, confirm_between_batches: bool) -> None:
    page = 1
    processed_count = 0
    processed_in_session = 0
    processed_ids = load_processed_ids()

    while True:
        params = {
            "per_page": per_page,
            "page": page,
            "status": "publish",
            "orderby": "date",
            "order": "desc",
            "_fields": "id,title,content,meta,link,status,featured_media"
        }
        r = sess.get(WP_POSTS_URL, params=params, timeout=60)
        if r.status_code == 400 and "rest_post_invalid_page_number" in r.text:
            break
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break

        info(f"Page {page} - posts: {len(batch)}")

        for p in batch:
            pid = int(p["id"])
            title_html = (p.get("title") or {}).get("rendered") or ""
            title = re.sub(r"<[^>]+>", " ", title_html).strip()
            content_html = (p.get("content") or {}).get("rendered") or ""
            link = p.get("link") or f"{WP_BASE}/?p={pid}"

            if pid in processed_ids:
                print(blue(title))
                print(blue("Already processed, skipped. ID:"), blue(str(pid)))
                print(blue("URL:"), blue(link))
                print()
                append_processed_id(pid)
                processed_count += 1
                processed_in_session += 1
                time.sleep(0.1)
                if target_count is not None and processed_in_session >= target_count:
                    ok("Target count reached.")
                    return
                if confirm_between_batches and processed_count % DEFAULT_BATCH == 0:
                    action = confirm_continue(30)
                    if action == "quit":
                        ok("Stopped by user.")
                        return
                continue

            featured_id = int(p.get("featured_media") or 0)
            if not featured_id:
                print(blue(title))
                print(blue("No featured image, skipped"))
                print(blue("URL:"), blue(link))
                print()
                append_processed_id(pid)
                processed_count += 1
                processed_in_session += 1
                time.sleep(0.1)
                if target_count is not None and processed_in_session >= target_count:
                    ok("Target count reached.")
                    return
                if confirm_between_batches and processed_count % DEFAULT_BATCH == 0:
                    action = confirm_continue(30)
                    if action == "quit":
                        ok("Stopped by user.")
                        return
                continue

            old = get_existing_meta(p)
            old_kw = old.get("_yoast_wpseo_focuskw", "")
            old_ti = old.get("_yoast_wpseo_title", "")
            old_md = old.get("_yoast_wpseo_metadesc", "")
            old_alt = wp_get_media_alt(sess, featured_id)

            try:
                gen_kw, gen_ti = generate_keyword_and_title(title, content_html, target_lang, site_context)
            except Exception as e:
                err(f"[{pid}] DeepSeek error (keyword/title): {e}")
                print()
                append_processed_id(pid)
                processed_count += 1
                processed_in_session += 1
                continue

            base_kw = coherent_keyword(gen_kw, title)
            base_kw = sanitize_text(base_kw)

            try:
                gen_md = generate_meta_with_prompt(title, content_html, target_lang, base_kw)
            except Exception as e:
                err(f"[{pid}] DeepSeek error (meta): {e}")
                print()
                append_processed_id(pid)
                processed_count += 1
                processed_in_session += 1
                continue

            want_ti = ensure_keyword_in_title(base_kw, gen_ti)
            want_md = finalize_meta(gen_md, base_kw)
            want_kw = base_kw

            change_needed = any([
                want_kw != old_kw,
                want_ti != old_ti,
                want_md != old_md,
            ])

            print(blue(title))
            print(blue("Change needed:"), green("yes") if change_needed else blue("no"))
            print(blue("Old keyword:    "), gray(old_kw))
            print(blue("New keyword:    "), green(want_kw))
            print(blue("Old Yoast title:"), gray(old_ti))
            print(blue("New Yoast title:"), green(want_ti))
            print(blue("Old description:"), gray(old_md))
            print(blue("New description:"), green(want_md))
            print(blue("Old image ALT:"), gray(old_alt))
            print(blue("New image ALT:"), green(want_kw))
            print(blue("URL:"), blue(link))

            if change_needed:
                try:
                    if wp_update_yoast(sess, pid, want_kw, want_md, want_ti):
                        ok(f"[{pid}] saved")
                        print(blue("Saved values:"))
                        print(blue("Keyword old -> new:"), gray(old_kw), "->", green(want_kw))
                        print(blue("Title old -> new:"), gray(old_ti), "->", green(want_ti))
                        print(blue("Meta old -> new:"), gray(old_md), "->", green(want_md))
                    else:
                        warn(f"[{pid}] not saved")
                except Exception as e:
                    err(f"[{pid}] update error: {e}")

            try:
                if wp_update_media_alt(sess, featured_id, want_kw):
                    ok(f"[media {featured_id}] alt set")
                    print(blue("ALT old -> new:"), gray(old_alt), "->", green(want_kw))
                else:
                    warn(f"[media {featured_id}] alt not set")
            except Exception as e:
                err(f"[media {featured_id}] alt error: {e}")

            print()
            append_processed_id(pid)
            processed_count += 1
            processed_in_session += 1
            time.sleep(0.1)
            if target_count is not None and processed_in_session >= target_count:
                ok("Target count reached.")
                return
            if confirm_between_batches and processed_count % DEFAULT_BATCH == 0:
                action = confirm_continue(30)
                if action == "quit":
                    ok("Stopped by user.")
                    return

        page += 1
        time.sleep(0.5)

    ok(f"Done. Processed posts: {processed_count}")

def main() -> None:
    parser = argparse.ArgumentParser(description="Batch optimize Yoast fields with DeepSeek. Published posts only.")
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH, help="Batch size per page. Default 100")
    parser.add_argument("--lang", type=str, default=os.getenv("TARGET_LANG", "").strip(),
                        help="Target language, e.g., de, en, fr. Empty means auto")
    parser.add_argument("--context", type=str, default=os.getenv("SITE_CONTEXT", "").strip(),
                        help="Site context for prompts")
    args = parser.parse_args()

    # Run-size selection
    try:
        choice = input("How many posts to process? a = all no pauses, 1 = next one, 100 = 100-post batches: ").strip().lower()
    except EOFError:
        choice = "100"

    if choice == "a":
        per_page = 100
        target_count = None
        confirm_between_batches = False
    elif choice == "1":
        per_page = 1
        target_count = 1
        confirm_between_batches = False
    else:
        per_page = 100
        target_count = None
        confirm_between_batches = True

    target_lang = args.lang
    site_context = args.context or os.getenv("SITE_CONTEXT", "").strip()
    if not site_context:
        site_context = "Information site about global cheese varieties for cheese lovers."

    sess = make_session()
    try:
        process_all(sess, per_page, target_lang, site_context, target_count, confirm_between_batches)
    except KeyboardInterrupt:
        warn("Stopped by user.")
    except Exception as e:
        err(f"Failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
