#!/usr/bin/env python3
"""front page! — WYSIWYG copy editing for plain static sites.

    python3 frontpage.py                → serve the current directory, open browser
    python3 frontpage.py ~/my-site      → serve another directory
    python3 frontpage.py -p 8080        → custom port (default 7777)

Click the "✎ edit" pill (bottom-right), then click any text on the page,
retype it in place, and click away (or hit Cmd/Ctrl+Enter). The change is
written straight back into your HTML source file. Esc cancels an edit.

Saving is a targeted find/replace on the original markup, so files keep
their formatting and diffs stay minimal. The matcher tolerates the ways
browser serialization differs from formatted source (line wraps inside
tags, `<path/>` vs `<path></path>`, entities vs literal characters).
No dependencies — Python 3.8+ standard library only.
"""
import argparse
import html
import json
import os
import re
import threading
import urllib.parse
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")
WS = set(" \t\n\r\f\v")  # not \xa0: nbsp must stay distinct from layout whitespace
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr"}

ROOT = os.getcwd()  # set for real in main()


def normalize(s):
    """Serialization-tolerant normal form of markup, plus a map from
    normalized index → source index (with one extra sentinel entry at the end).

    Normalizations, chosen to make formatted source (prettier et al.) and the
    DOM's innerHTML serialization compare equal:
      - whitespace runs collapse to one space; inside tags they vanish
        entirely before `>` / `/>` (formatters wrap attributes and closing
        brackets onto their own lines, the DOM never does)
      - `<foo ... />` becomes `<foo ...></foo>` for non-void elements
        (the DOM expands self-closing SVG tags) and `<br />` becomes `<br>`
      - single-character entity references are decoded, in text and in
        quoted attribute values (`&amp;` vs a literal `&`)
    """
    out, idx = [], []
    i, n = 0, len(s)
    in_tag = False
    quote = None
    tagname = ""
    reading_name = False
    closing = False

    def emit(ch, src_i):
        out.append(ch)
        idx.append(src_i)

    while i < n:
        c = s[i]
        if in_tag:
            if quote:
                if c == quote:
                    quote = None
                    emit(c, i)
                    i += 1
                    continue
                m = ENTITY.match(s, i)
                if m:
                    dec = html.unescape(m.group(0))
                    if len(dec) == 1 and dec != m.group(0):
                        emit(dec, i)
                        i = m.end()
                        continue
                emit(c, i)
                i += 1
                continue
            if c in "\"'":
                quote = c
                reading_name = False
                emit(c, i)
                i += 1
                continue
            if c in WS:
                j = i
                while j < n and s[j] in WS:
                    j += 1
                reading_name = False
                # drop the run entirely if the tag is about to close
                if j < n and (s[j] == ">" or (s[j] == "/" and s[j + 1:j + 2] == ">")):
                    i = j
                    continue
                emit(" ", i)
                i = j
                continue
            if c == "/" and s[i + 1:i + 2] == ">":
                emit(">", i)
                end = i + 2
                if tagname and not closing and tagname.lower() not in VOID:
                    for ch in "</" + tagname + ">":
                        emit(ch, end)
                in_tag = False
                i = end
                continue
            if c == ">":
                emit(">", i)
                in_tag = False
                i += 1
                continue
            if reading_name:
                if c.isalnum() or c in "-:":
                    tagname += c
                else:
                    reading_name = False
            emit(c, i)
            i += 1
            continue
        if c == "<":
            in_tag = True
            quote = None
            tagname = ""
            closing = s[i + 1:i + 2] == "/"
            reading_name = not closing
            emit(c, i)
            i += 1
            continue
        m = ENTITY.match(s, i)
        if m:
            dec = html.unescape(m.group(0))
            if len(dec) == 1 and dec != m.group(0):
                emit(dec, i)
                i = m.end()
                continue
        if c in WS:
            j = i
            while j < n and s[j] in WS:
                j += 1
            emit(" ", i)
            i = j
            continue
        emit(c, i)
        i += 1
    idx.append(n)
    return "".join(out), idx


def exact_unique(hay, needle):
    if needle and hay.count(needle) == 1:
        start = hay.index(needle)
        return start, start + len(needle)
    return None


def normalized_unique(hay, needle):
    nhay, imap = normalize(hay)
    nneedle, _ = normalize(needle)
    if nneedle and nhay.count(nneedle) == 1:
        start = nhay.index(nneedle)
        return imap[start], imap[start + len(nneedle)]
    return None


def fragments(old, new):
    """Yield (find, replace) pairs from tightest to loosest around the change.

    Only the changed core plus K chars of surrounding context needs to match
    the source — serialization quirks elsewhere in the element stop mattering,
    and the written diff stays minimal.
    """
    p = 0
    lim = min(len(old), len(new))
    while p < lim and old[p] == new[p]:
        p += 1
    s = 0
    while s < lim - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    for k in (32, 64, 128, 256, 16, None):
        k1 = p if k is None else min(k, p)
        k2 = s if k is None else min(k, s)
        find = old[p - k1: len(old) - s + k2]
        repl = old[p - k1: p] + new[p: len(new) - s] + old[len(old) - s: len(old) - s + k2]
        yield find, repl


def locate(src, old, new):
    """Return (span, replacement) for old→new in src, or (None, None)."""
    span = exact_unique(src, old)
    if span:
        return span, new
    for find, repl in fragments(old, new):
        span = exact_unique(src, find) or normalized_unique(src, find)
        if span:
            return span, repl
    return None, None


def try_save(filepath, old, new, ctx):
    with open(filepath, encoding="utf-8") as f:
        src = f.read()
    span, repl = locate(src, old, new)
    if span is None and ctx and old in ctx:
        # anchor to the parent element's markup, then search inside it
        cspan = exact_unique(src, ctx) or normalized_unique(src, ctx)
        if cspan:
            inner, repl = locate(src[cspan[0]:cspan[1]], old, new)
            if inner:
                span = (cspan[0] + inner[0], cspan[0] + inner[1])
    if span is None:
        return False
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(src[:span[0]] + repl + src[span[1]:])
    return True


def other_pages_with(old, saved_file):
    """Other .html files under ROOT containing the same original markup."""
    hits = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if not name.endswith(".html"):
                continue
            path = os.path.join(dirpath, name)
            if path == saved_file:
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    if old in f.read():
                        hits.append(os.path.relpath(path, ROOT))
            except (OSError, UnicodeDecodeError):
                pass
    return sorted(hits)


EDITOR_JS = r"""
(() => {
  const BLOCKS = "p,h1,h2,h3,h4,h5,h6,li,blockquote,figcaption,td,th,dt,dd,summary";
  const INLINE = "a,span,em,strong,small,time,cite,button,label";
  let on = false, cur = null, orig = null, ctx = null, hovered = null;

  const css = document.createElement("style");
  css.textContent = ".__eh{outline:1px dashed #888 !important;cursor:text !important}" +
                    ".__ea{outline:2px solid #2f81f7 !important;cursor:text !important}";
  document.head.appendChild(css);

  const btn = document.createElement("button");
  btn.id = "__edit_btn";
  btn.textContent = "✎ edit";
  Object.assign(btn.style, {
    position: "fixed", bottom: "16px", right: "16px", zIndex: 2147483647,
    padding: "8px 14px", borderRadius: "999px", border: "1px solid #888",
    background: "#111", color: "#fff", font: "13px/1 system-ui, sans-serif",
    cursor: "pointer", opacity: "0.85"
  });
  document.body.appendChild(btn);

  const toastEl = document.createElement("div");
  toastEl.id = "__edit_toast";
  Object.assign(toastEl.style, {
    position: "fixed", bottom: "60px", right: "16px", zIndex: 2147483647,
    padding: "8px 14px", borderRadius: "8px", maxWidth: "340px",
    font: "13px/1.4 system-ui, sans-serif", display: "none",
    transition: "opacity .3s", whiteSpace: "pre-wrap"
  });
  document.body.appendChild(toastEl);
  let toastTimer = null;
  function toast(msg, ok) {
    toastEl.textContent = msg;
    toastEl.style.background = ok ? "#0a5c2e" : "#7a1f1f";
    toastEl.style.color = "#fff";
    toastEl.style.display = "block";
    toastEl.style.opacity = "1";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.style.opacity = "0";
      setTimeout(() => { toastEl.style.display = "none"; }, 300);
    }, ok ? 2500 : 8000);
  }

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (cur) commit();
    on = !on;
    btn.textContent = on ? "✓ editing — click any text" : "✎ edit";
    btn.style.background = on ? "#0a5c2e" : "#111";
    if (!on && hovered) { hovered.classList.remove("__eh"); hovered = null; }
  });

  function pick(target) {
    if (!(target instanceof Element)) return null;
    return target.closest(BLOCKS) || target.closest(INLINE);
  }

  // parent markup as an anchor for the server, minus runtime artifacts
  function ctxOf(t) {
    const p = t.parentElement;
    if (!p || p === document.body || p === document.documentElement) return null;
    const c = p.cloneNode(true);
    c.querySelectorAll("#__edit_btn,#__edit_toast").forEach((el) => el.remove());
    c.querySelectorAll(".__eh,.__ea").forEach((el) => {
      el.classList.remove("__eh", "__ea");
      if (!el.getAttribute("class")) el.removeAttribute("class");
    });
    c.querySelectorAll("[contenteditable]").forEach((el) => el.removeAttribute("contenteditable"));
    return c.innerHTML;
  }

  document.addEventListener("mouseover", (e) => {
    if (!on || cur) return;
    if (e.target.closest("#__edit_btn,#__edit_toast")) return;
    const t = pick(e.target);
    if (hovered && hovered !== t) hovered.classList.remove("__eh");
    hovered = t;
    if (t) t.classList.add("__eh");
  }, true);
  document.addEventListener("mouseout", () => {
    if (hovered && hovered !== cur) { hovered.classList.remove("__eh"); hovered = null; }
  }, true);

  document.addEventListener("click", (e) => {
    if (!on) return;
    if (e.target.closest("#__edit_btn,#__edit_toast")) return;
    const t = pick(e.target);
    if (!t) return;
    e.preventDefault();
    e.stopPropagation();
    if (cur === t) return;
    if (cur) commit();
    begin(t, e);
  }, true);

  function begin(t, e) {
    cur = t;
    t.classList.remove("__eh");
    // baseline: what we believe is on disk for this element — survives a
    // failed save, so retyping and re-saving still sends the right "old"
    if (t.__baseline === undefined) t.__baseline = t.innerHTML;
    orig = t.__baseline;
    ctx = ctxOf(t);
    t.contentEditable = "true";
    t.classList.add("__ea");
    t.focus({ preventScroll: true });
    try {
      const r = document.caretRangeFromPoint(e.clientX, e.clientY);
      if (r) {
        const sel = getSelection();
        sel.removeAllRanges();
        sel.addRange(r);
      }
    } catch (_) {}
    t.addEventListener("keydown", onKey);
    t.addEventListener("focusout", onBlur);
  }

  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); cancel(); }
    else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); commit(); }
  }
  function onBlur() { if (cur) commit(); }

  function end() {
    const t = cur;
    cur = null;
    t.contentEditable = "false";
    t.classList.remove("__ea");
    if (!t.getAttribute("class")) t.removeAttribute("class");
    t.removeEventListener("keydown", onKey);
    t.removeEventListener("focusout", onBlur);
    return t;
  }

  function cancel() {
    const t = end();
    t.innerHTML = t.__baseline !== undefined ? t.__baseline : orig;
  }

  async function commit() {
    const t = end();
    const now = t.innerHTML;
    if (now === orig) return;
    let res;
    try {
      res = await fetch("/__save__", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: location.pathname, old: orig, new: now, ctx })
      }).then((r) => r.json());
    } catch (_) {
      res = { ok: false, error: "editor server not reachable" };
    }
    if (res.ok) {
      t.__baseline = now;
      let msg = "saved → " + res.file;
      if (res.also && res.also.length) {
        msg += "\nsame text also appears in: " + res.also.join(", ");
      }
      toast(msg, true);
    } else {
      toast("⚠ not saved: " + (res.error || "couldn't locate this text in the source") +
            "\n(change kept on screen — click it and save again after a fix, " +
            "or see the console for old/new text)", false);
      console.log("[frontpage] file save failed.\nold:", orig, "\nnew:", now);
    }
  }
})();
"""

INJECT_TAG = '<script src="/__edit__.js" defer></script>'


class Handler(SimpleHTTPRequestHandler):
    def resolve(self, urlpath):
        rel = urllib.parse.unquote(urlpath.split("?")[0].split("#")[0]).lstrip("/")
        cand = os.path.normpath(os.path.join(ROOT, rel or "index.html"))
        if cand != ROOT and not cand.startswith(ROOT + os.sep):
            return None
        if os.path.isdir(cand):
            cand = os.path.join(cand, "index.html")
        if not os.path.exists(cand) and os.path.exists(cand + ".html"):
            cand += ".html"
        return cand if os.path.isfile(cand) else None

    def send_body(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/__edit__.js":
            return self.send_body(EDITOR_JS.encode(), "application/javascript; charset=utf-8")
        target = self.resolve(self.path)
        if target and target.endswith(".html"):
            with open(target, encoding="utf-8") as f:
                src = f.read()
            if "</body>" in src:
                src = src.replace("</body>", INJECT_TAG + "\n</body>", 1)
            else:
                src += INJECT_TAG
            return self.send_body(src.encode(), "text/html; charset=utf-8")
        return super().do_GET()

    def do_POST(self):
        if self.path != "/__save__":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        data = json.loads(self.rfile.read(length))
        old, new, ctx = data.get("old", ""), data.get("new", ""), data.get("ctx")
        page = self.resolve(data.get("path", "/"))

        if page and try_save(page, old, new, ctx):
            rel = os.path.relpath(page, ROOT)
            print(f"  saved {rel}: {old[:60]!r} -> {new[:60]!r}", flush=True)
            resp = {"ok": True, "file": rel, "also": other_pages_with(old, page)}
        else:
            print(f"  FAILED save: {old[:80]!r}", flush=True)
            resp = {"ok": False, "error": None}
        body = json.dumps(resp).encode()
        self.send_body(body, "application/json; charset=utf-8")

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet; saves are printed explicitly


def main():
    global ROOT
    ap = argparse.ArgumentParser(
        description="front page! — click text on your static site, retype it, "
                    "and it saves to the HTML source.")
    ap.add_argument("directory", nargs="?", default=".",
                    help="site directory to serve (default: current directory)")
    ap.add_argument("-p", "--port", type=int, default=7777)
    ap.add_argument("--no-open", action="store_true",
                    help="don't open the browser automatically")
    args = ap.parse_args()

    ROOT = os.path.abspath(args.directory)
    if not os.path.isdir(ROOT):
        ap.error(f"not a directory: {ROOT}")
    os.chdir(ROOT)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://localhost:{args.port}/"
    print(f"front page! editing {ROOT}", flush=True)
    print(f"  {url}  (ctrl+c to stop)", flush=True)
    print("  click the ✎ pill, click any text, retype, click away — it saves to the file", flush=True)
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
