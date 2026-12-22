#!/usr/bin/env python3
"""
Grok Web CLI — Playwright browser automation for grok.com.
Auth: Firefox sso cookie (auto-extracted). No API key needed.

Setup:
  pip install playwright && playwright install chromium
  python grok.py --login            # One-time: sign in via visible browser
  
Usage:
  python grok.py "prompt"                              # Send a prompt (browser backend)
  python grok.py --http "prompt"                       # Direct /rest/ HTTP backend
  python grok.py --models | --list | --rate-limits | --doctor
  python grok.py -o /tmp/out.md "prompt"               # JSON pointer output (agent-native)
  python grok.py -c chat.json "multi-turn prompt"      # Conversation persistence
  python grok.py --brief "concise answer"              # Terse mode
  python grok.py --save-auth                           # Re-extract cookies
  python grok.py --login                               # Interactive browser login

Agent-native output (use -o flag):
  {"ok":true,"f":"/tmp/out.md","s":450,"b":2,"m":"fast","t":22.3}

Model: Grok 4.3 Fast (free tier). Expert/Heavy models require SuperGrok subscription.
"""

import os, sys, json, time, argparse, sqlite3, shutil, re, platform
from pathlib import Path

HOME = Path.home()
DIR = HOME / ".grok-cli"
AUTH_FILE = DIR / "auth.json"
CONV_DIR = DIR / "conversations"
BASE_URL = "https://grok.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# Model: Grok 4.3 Fast (free tier)
# auto, expert, heavy require SuperGrok subscription
MODEL_FAST = "fast"
MODELS = [MODEL_FAST]
MODEL_LABELS = {MODEL_FAST: "Fast"}

_Q = False
_BRIEF = False


def fail(code, msg):
    print(json.dumps({"ok": False, "err": code, "msg": str(msg)[:500]}, ensure_ascii=False))
    sys.exit(1)


def log(msg):
    if not _Q and sys.stderr.isatty():
        print(f"[grok] {msg}", file=sys.stderr)


def find_firefox_profiles():
    """Find Firefox profile directories across platforms.
    
    Order: FIREFOX_PROFILE_DIR env var → auto-detect OS-specific paths.
    Returns list of Path objects.
    """
    env_dir = os.environ.get("FIREFOX_PROFILE_DIR")
    if env_dir:
        p = Path(env_dir)
        return [p] if p.exists() else []
    
    system = platform.system()
    candidates = []
    
    if system == "Linux":
        # Standard Linux + WSL (Windows Firefox under /mnt/c)
        candidates = [
            Path("/mnt/c/Users"),       # WSL: scan all Windows users
            HOME / ".mozilla" / "firefox",
        ]
    elif system == "Darwin":
        candidates = [
            HOME / "Library" / "Application Support" / "Firefox" / "Profiles",
        ]
    elif system == "Windows":
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "Profiles",
        ]
    
    profiles = []
    for base in candidates:
        if not base.exists():
            continue
        if base.name == "Users":
            # WSL: scan all Windows user directories
            for user_dir in base.iterdir():
                if not user_dir.is_dir() or user_dir.name.startswith('.'):
                    continue
                ff = user_dir / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"
                if ff.exists():
                    profiles.extend(ff.iterdir())
        elif base.name == "Profiles":
            profiles.extend(base.iterdir())
        elif base.name == "firefox":
            for child in base.iterdir():
                if child.is_dir() and (child / "cookies.sqlite").exists():
                    profiles.append(child)
        else:
            for child in base.iterdir():
                if child.is_dir():
                    profiles.append(child)
    
    return [p for p in profiles if p.is_dir()]


def extract_firefox_cookies():
    """Extract grok.com cookies from Firefox profiles."""
    best = {}
    for profile in find_firefox_profiles():
        cookies_file = profile / "cookies.sqlite"
        if not cookies_file.exists():
            continue
        try:
            tmp = Path(f"/tmp/grok_ff_{os.getpid()}_{profile.name}.sqlite")
            shutil.copy2(str(cookies_file), str(tmp))
            conn = sqlite3.connect(str(tmp))
            cur = conn.cursor()
            cur.execute(
                "SELECT name,value,host FROM moz_cookies "
                "WHERE host LIKE '%grok.com' "
                "AND name IN ('sso','sso-rw','cf_clearance','__cf_bm')"
            )
            rows = cur.fetchall()
            conn.close()
            tmp.unlink(missing_ok=True)
            
            if len(rows) > len(best):
                best = {}
                for name, value, host in rows:
                    best[name] = value.strip('"')
        except Exception:
            pass
    return best


def load_auth():
    """Load auth from file or extract from browser."""
    if AUTH_FILE.exists():
        try:
            return json.loads(AUTH_FILE.read_text())
        except Exception:
            pass
    
    cookies = extract_firefox_cookies()
    if cookies:
        auth = {"cookies": cookies}
        AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTH_FILE.write_text(json.dumps(auth))
        return auth
    
    return {}


def setup_cookies(context, auth):
    """Inject cookies into Playwright context."""
    for name, value in auth.get("cookies", {}).items():
        context.add_cookies([{
            "name": name, "value": value,
            "domain": ".grok.com", "path": "/",
            "httpOnly": name in ("sso", "sso-rw"),
            "secure": True, "sameSite": "None",
        }])


def dismiss_modals(page):
    """Dismiss cookie consent and popup modals."""
    for text in ["Close", "Accept", "Accept All", "Dismiss", "Got it", "Maybe later"]:
        try:
            btns = page.locator(f'button:has-text("{text}")')
            for i in range(btns.count()):
                btn = btns.nth(i)
                if btn.is_visible():
                    btn.click()
                    time.sleep(0.5)
        except Exception:
            pass


def switch_model(page, model):
    """Switch model via the model selector dropdown."""
    if model == MODEL_FAST:
        return
    
    label = MODEL_LABELS.get(model, model)
    
    try:
        model_btn = page.locator(
            'button:has-text("Fast"), button:has-text("Auto"), '
            'button:has-text("Expert"), button:has-text("Heavy")'
        ).first
        if model_btn.count() > 0:
            current = model_btn.inner_text()
            if label in current:
                return
            model_btn.click()
            time.sleep(1.5)
        
        option = page.locator(f'[role="menuitem"]:has-text("{label}")').first
        if option.count() > 0 and option.is_visible():
            option.click()
            time.sleep(2)
            log(f"Model: {label}")
        else:
            option = page.locator(f'[role="menu"] text="{label}"').first
            if option.count() > 0:
                option.click()
                time.sleep(2)
                log(f"Model: {label}")
    except Exception as e:
        log(f"Model switch: {e}")


def load_conv(conv_file):
    """Load conversation state."""
    if conv_file and Path(conv_file).exists():
        try:
            return json.loads(Path(conv_file).read_text())
        except Exception:
            pass
    return {}


def save_conv(conv_file, conv):
    """Save conversation state."""
    if conv_file:
        CONV_DIR.mkdir(parents=True, exist_ok=True)
        Path(conv_file).write_text(json.dumps(conv))


def extract_response(page):
    """Extract the last assistant response from the Grok chat page.
    
    Grok uses 'message-bubble' class divs — one per message.
    The last one is always the assistant's response.
    """
    try:
        js_result = page.evaluate("""() => {
            const bubbles = document.querySelectorAll('[class*="message-bubble"]');
            if (bubbles.length > 0) {
                return bubbles[bubbles.length - 1].textContent.trim();
            }
            return '';
        }""")
        
        text = ""
        if js_result and len(js_result.strip()) > 5:
            text = js_result.strip()
        else:
            body = page.locator("body").inner_text()
            if body:
                text = body
        
        if text:
            text = re.sub(r'^Thought for \d+s\s*', '', text)
            text = re.sub(
                r'\n+(Fast|Auto|Expert|Heavy|Ask Grok anything|'
                r'What do you want to know\?|Search|New Chat|Imagine).*$',
                '', text, flags=re.DOTALL
            )
            return text.strip()
        
        return ""
    except Exception as e:
        log(f"Extraction: {e}")
        return ""


def send_prompt(page, prompt, model=MODEL_FAST):
    """Send a prompt and wait for the response. Returns (text, elapsed_seconds)."""
    dismiss_modals(page)
    
    if _BRIEF:
        prompt = "Be concise. " + prompt
    
    switch_model(page, model)
    
    # Find input element (TipTap/ProseMirror contenteditable div)
    input_el = None
    is_tiptap = False
    
    for sel in ['[contenteditable="true"]', '[role="textbox"]', '.ProseMirror']:
        el = page.locator(sel).first
        if el.count() > 0:
            try:
                el.wait_for(state="visible", timeout=3000)
                input_el = el
                is_tiptap = True
                break
            except Exception:
                pass
    
    if input_el is None:
        for sel in ['textarea:visible', 'textarea:not([aria-hidden])']:
            el = page.locator(sel).first
            if el.count() > 0:
                try:
                    el.wait_for(state="visible", timeout=3000)
                    input_el = el
                    break
                except Exception:
                    pass
    
    if input_el is None:
        fail("no-input", "Cannot find input element on grok.com")
    
    # Type the prompt
    if is_tiptap:
        input_el.click(force=True)
        time.sleep(0.5)
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        time.sleep(0.2)
        page.keyboard.type(prompt, delay=10)
    else:
        input_el.click()
        time.sleep(0.5)
        input_el.fill(prompt)
    
    time.sleep(0.5)
    
    # Submit: Enter, then fallback to button click
    input_el.press("Enter")
    time.sleep(1)
    
    for btn_text in ["Submit", "Send", "→"]:
        btn = page.locator(f'button:has-text("{btn_text}")').first
        if btn.count() > 0:
            try:
                if btn.is_visible() and btn.is_enabled():
                    btn.click()
                    time.sleep(1)
                    break
            except Exception:
                pass
    
    # Wait for response completion
    log("Waiting for response...")
    deadline = time.time() + 120
    started = time.time()
    
    while time.time() < deadline:
        stop_btns = page.locator('button:has-text("Stop"), button[aria-label="Stop"]')
        copy_btns = page.locator('button:has-text("Copy"), button[aria-label="Copy"]')
        
        stop_visible = copy_visible = False
        try:
            if stop_btns.count() > 0:
                stop_visible = stop_btns.first.is_visible()
        except Exception:
            pass
        try:
            if copy_btns.count() > 0:
                copy_visible = copy_btns.first.is_visible()
        except Exception:
            pass
        
        if not stop_visible and copy_visible:
            time.sleep(2)
            break
        
        if not stop_visible and time.time() - started > 10:
            time.sleep(2)
            try:
                if stop_btns.count() == 0 or not stop_btns.first.is_visible():
                    break
            except Exception:
                break
        
        time.sleep(2)
    else:
        log("Timeout — extracting partial response...")
    
    elapsed = time.time() - started
    time.sleep(1)
    return extract_response(page), elapsed


def run_browser_login():
    """Open visible browser for one-time login. Saves cookies to auth.json."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        fail("no-playwright", "Playwright not installed. Run: pip install playwright && playwright install chromium")
    
    log("Opening browser for login. Sign in to Grok, then close the browser.")
    
    profile_dir = DIR / "profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            viewport={"width": 1280, "height": 800},
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
        time.sleep(3)
        
        log("Waiting for login... (timeout: 10 minutes)")
        
        for _ in range(600):
            signin = page.locator('button:has-text("Sign in")').count()
            if signin == 0:
                cookies = context.cookies()
                auth = {"cookies": {}}
                for c in cookies:
                    if 'grok.com' in c.get('domain', ''):
                        auth["cookies"][c['name']] = c['value']
                
                AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
                AUTH_FILE.write_text(json.dumps(auth))
                log("Login successful! Auth saved to ~/.grok-cli/auth.json")
                context.close()
                return True
            time.sleep(1)
        
        context.close()
        fail("login-timeout", "Login timed out after 10 minutes.")


def grok_chat(prompt, model=MODEL_FAST, conv_file=None, fresh=False):
    """Main chat function. Returns (response_text, elapsed_seconds)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        fail("no-playwright", "Playwright not installed. Run: pip install playwright && playwright install chromium")
    
    auth = load_auth()
    if not auth or not auth.get("cookies", {}).get("sso"):
        fail("no-auth", "Not logged in. Run: python grok.py --login")
    
    conv = {} if fresh else load_conv(conv_file)
    
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=UA,
        )
        setup_cookies(context, auth)
        page = context.new_page()
        
        log("Loading grok.com...")
        
        if conv.get("url") and not fresh:
            page.goto(conv["url"], wait_until="domcontentloaded", timeout=30000)
        else:
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
        
        time.sleep(8)
        dismiss_modals(page)
        time.sleep(2)
        
        # Verify authentication
        deadline = time.time() + 15
        logged_in = False
        while time.time() < deadline:
            signin = page.locator('button:has-text("Sign in")').count()
            signup = page.locator('button:has-text("Sign up")').count()
            if signin == 0 and signup == 0:
                logged_in = True
                break
            time.sleep(2)
        
        if not logged_in:
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
            time.sleep(8)
            dismiss_modals(page)
            time.sleep(2)
            signin = page.locator('button:has-text("Sign in")').count()
            signup = page.locator('button:has-text("Sign up")').count()
            if signin > 0 or signup > 0:
                browser.close()
                fail("auth-expired", "Session expired. Run: python grok.py --login")
        
        dismiss_modals(page)
        
        log(f"Sending (model={model})...")
        response_text, elapsed = send_prompt(page, prompt, model)
        
        conv["url"] = page.url
        browser.close()
    
    save_conv(conv_file, conv)
    return response_text, elapsed


# ---------------------------------------------------------------------------
# HTTP backend (mapped 2026-12-22: Colab browser capture + JS bundle analysis;
# see docs/BACKEND.md). Stdlib only. Auth = same sso cookies as browser mode.
# Authenticated chat verified live 2026-12-22 (see docs/BACKEND.md).
# ---------------------------------------------------------------------------
import urllib.request, urllib.error, uuid, http.client

# Verified live 2026-12-22: chat requires modelMode (modelName alone, e.g.
# "grok-3", returns "Invalid request. Please update your client." as the
# reply text; "fast" as modelName is "Model is not found").
MODEL_MODES = {
    "fast": "MODEL_MODE_FAST",
    "expert": "MODEL_MODE_EXPERT",
    "heavy": "MODEL_MODE_HEAVY",
    "auto": "MODEL_MODE_AUTO",
    "build": "MODEL_MODE_BUILD",
    "grok-4.1": "MODEL_MODE_GROK_4_1",
    "grok-4.1-thinking": "MODEL_MODE_GROK_4_1_THINKING",
}
DEVICE_ENV_INFO = {"darkModeEnabled": False, "devicePixelRatio": 1,
                   "screenWidth": 1280, "screenHeight": 800,
                   "viewportWidth": 1280, "viewportHeight": 800}

class GrokHTTPError(Exception):
    def __init__(self, code, msg, status=None):
        super().__init__(msg)
        self.code, self.msg, self.status = code, msg, status

def classify_http_error(status, body_text):
    """Map a grok.com error response to a stable machine-readable code."""
    low = (body_text or "").lower()
    if status == 401 or "unauthenticated" in low or "no credentials" in low:
        return "auth-expired"
    if status == 403 and ("cloudflare" in low or "challenge" in low or "cf-" in low):
        return "bot-blocked"
    if status == 403:
        return "forbidden"
    if status == 429:
        return "rate-limited"
    if status == 404:
        return "not-found"
    return f"http-{status}"

def parse_cookie_jar(text):
    """Parse a user-supplied cookie jar: Netscape cookies.txt, JSON list/dict,
    or a raw Cookie header line. Returns {name: value} for grok.com cookies
    (all cookies when the format carries no domain)."""
    text = text.strip()
    cookies = {}
    if not text:
        return cookies
    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict) and "cookies" in data:
            data = data["cookies"]
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
        for c in data:
            if isinstance(c, dict) and c.get("name"):
                dom = c.get("domain", "")
                if not dom or "grok.com" in dom:
                    cookies[c["name"]] = str(c.get("value", ""))
        return cookies
    if "\t" in text:  # Netscape
        for line in text.splitlines():
            if not line or line.startswith("#") and not line.startswith("#HttpOnly_"):
                continue
            parts = line.replace("#HttpOnly_", "").split("\t")
            if len(parts) >= 7 and "grok.com" in parts[0]:
                cookies[parts[5]] = parts[6].strip().strip('"')
        return cookies
    for pair in text.split(";"):  # Cookie header
        if "=" in pair:
            k, v = pair.split("=", 1)
            cookies[k.strip()] = v.strip().strip('"')
    return cookies

def save_auth_cookies(cookies):
    DIR.mkdir(parents=True, exist_ok=True)
    AUTH_FILE.write_text(json.dumps({"cookies": cookies}))
    try:
        os.chmod(AUTH_FILE, 0o600)
    except Exception:
        pass

class GrokHTTP:
    """Direct client for grok.com's /rest/ JSON backend (gRPC-gateway style:
    errors are {"code": int, "message": str, "details": []}; chat streams
    are newline-delimited JSON)."""

    def __init__(self, auth=None, timeout=180, opener=None):
        self.cookies = (auth or load_auth()).get("cookies", {})
        self.timeout = timeout
        self._opener = opener  # injectable for tests

    def _headers(self, extra=None):
        h = {
            "User-Agent": UA,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": BASE_URL,
            "Referer": BASE_URL + "/",
            "x-xai-request-id": str(uuid.uuid4()),
        }
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if extra:
            h.update(extra)
        return h

    def _open(self, req):
        if self._opener is not None:
            return self._opener(req)
        return urllib.request.urlopen(req, timeout=self.timeout)

    def request_json(self, method, path, body=None):
        # grok.com chunked responses occasionally drop mid-read through
        # some egress proxies (IncompleteRead/RemoteDisconnected); retry.
        last = None
        for attempt in range(6):
            if attempt:
                time.sleep(0.4 * attempt)
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(BASE_URL + path, data=data,
                                         headers=self._headers(), method=method)
            try:
                with self._open(req) as r:
                    text = r.read().decode("utf-8", "replace")
                return json.loads(text) if text.strip() else {}
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                raise GrokHTTPError(classify_http_error(e.code, text),
                                    text[:300], e.code)
            except (urllib.error.URLError, http.client.HTTPException,
                    ConnectionError, TimeoutError) as e:
                last = e
        raise GrokHTTPError("network", str(last)[:300])

    def stream_chat(self, path, body):
        """POST a chat request; yield parsed NDJSON events."""
        resp, last = None, None
        for _ in range(3):
            req = urllib.request.Request(BASE_URL + path,
                                         data=json.dumps(body).encode(),
                                         headers=self._headers(), method="POST")
            try:
                resp = self._open(req)
                break
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                raise GrokHTTPError(classify_http_error(e.code, text),
                                    text[:300], e.code)
            except (urllib.error.URLError, http.client.HTTPException,
                    ConnectionError, TimeoutError) as e:
                last = e
        if resp is None:
            raise GrokHTTPError("network", str(last)[:300])
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip() \
                    if isinstance(raw, (bytes, bytearray)) else raw.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue

    # -- mapped endpoints ---------------------------------------------------
    def session_status(self):
        return self.request_json("GET", "/api/auth/session")

    def models(self, locale="en"):
        return self.request_json("POST", "/rest/models", {"locale": locale})

    def rate_limits(self, model=MODEL_FAST):
        return self.request_json("POST", "/rest/rate-limits",
                                 {"modelName": model})

    def list_conversations(self, page_size=20, page_token=None):
        q = f"?pageSize={int(page_size)}"
        if page_token:
            q += f"&pageToken={urllib.request.quote(str(page_token))}"
        return self.request_json("GET", "/rest/app-chat/conversations" + q)

    def get_conversation(self, conversation_id):
        return self.request_json(
            "GET", f"/rest/app-chat/conversations/{conversation_id}")

    def delete_conversation(self, conversation_id):
        return self.request_json(
            "DELETE", f"/rest/app-chat/conversations/{conversation_id}")

    def chat(self, prompt, model=MODEL_FAST, conversation_id=None,
             parent_response_id=None, temporary=False, disable_search=False):
        """Send one message. Returns (text, conversation_id, response_id).
        New conversation: POST /rest/app-chat/conversations/new
        Follow-up:        POST /rest/app-chat/conversations/{id}/responses"""
        if _BRIEF:
            prompt = "Be concise. " + prompt
        mode = MODEL_MODES.get(model.lower())
        common = {
            "message": prompt,
            "modelMode": mode,
            "modelName": None if mode else model,
            "disableSearch": disable_search,
            "enableImageGeneration": True, "imageAttachments": [],
            "fileAttachments": [], "enableImageStreaming": True,
            "imageGenerationCount": 2, "forceConcise": False,
            "enableSideBySide": True, "sendFinalMetadata": True,
            "deepsearchPreset": "", "isReasoning": False,
            "disableTextFollowUps": False, "disableMemory": False,
            "skipResponseCache": False, "isAsyncChat": False,
            "deviceEnvInfo": DEVICE_ENV_INFO,
        }
        if conversation_id:
            path = f"/rest/app-chat/conversations/{conversation_id}/responses"
            body = {**common, "parentResponseId": parent_response_id}
        else:
            path = "/rest/app-chat/conversations/new"
            body = {**common, "temporary": temporary}
        body = {k: v for k, v in body.items() if v is not None}
        return collect_stream(self.stream_chat(path, body),
                              conversation_id)

def collect_stream(events, conversation_id=None):
    """Fold NDJSON chat events into (text, conversation_id, response_id).
    Event shape: {"result": {"response": {"token": delta, "isThinking": bool,
    "modelResponse": {"responseId":..., "message": full, ...},
    "userResponse": {...}}, "conversation": {"conversationId":...},
    "title": {...}}, "error": {...}}"""
    tokens, final_text, response_id = [], "", None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("error"):
            err = ev["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise GrokHTTPError(classify_http_error(401 if "credential" in msg.lower() else 400, msg), msg[:300])
        result = ev.get("result") or {}
        conv = result.get("conversation") or {}
        if conv.get("conversationId"):
            conversation_id = conv["conversationId"]
        # New-conversation stream wraps events in result.response{...};
        # follow-up stream is flat: result.{token,modelResponse,...}.
        resp = result.get("response") or result
        model_resp = resp.get("modelResponse") or {}
        if model_resp.get("responseId"):
            response_id = model_resp["responseId"]
        if model_resp.get("message"):
            final_text = model_resp["message"]
        tok = resp.get("token")
        if tok and not resp.get("isThinking"):
            tokens.append(tok)
    text = final_text or "".join(tokens)
    return text.strip(), conversation_id, response_id

ASSETS_BASE = "https://assets.x.ai/"

def extract_media(events):
    """Extract generated-media descriptors from chat stream events.
    Verified live 2026-12-23: image generation arrives as cardAttachment
    events whose jsonData holds image_chunk{imageUrl (relative path),
    progress, mimeType, imageModel}; final chunk progress=100.
    Download URL = ASSETS_BASE + imageUrl. Also collects
    modelResponse.generatedImageUrls when present."""
    media, seen = [], set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        result = ev.get("result") or {}
        resp = result.get("response") or result
        mr = resp.get("modelResponse") or {}
        for url in mr.get("generatedImageUrls") or []:
            if url not in seen:
                seen.add(url)
                media.append({"kind": "image", "url": url})
        ca = resp.get("cardAttachment") or {}
        if ca.get("jsonData"):
            try:
                card = json.loads(ca["jsonData"])
            except Exception:
                continue
            chunk = card.get("image_chunk") or {}
            if chunk.get("progress") == 100 and chunk.get("imageUrl"):
                url = ASSETS_BASE + chunk["imageUrl"].lstrip("/")
                if url not in seen:
                    seen.add(url)
                    media.append({"kind": "image", "url": url,
                                  "mime": chunk.get("mimeType"),
                                  "model": chunk.get("imageModel"),
                                  "resolution": card.get("resolution")})
            vchunk = card.get("video_chunk") or {}
            if vchunk.get("progress") == 100 and vchunk.get("videoUrl"):
                url = ASSETS_BASE + vchunk["videoUrl"].lstrip("/")
                if url not in seen:
                    seen.add(url)
                    media.append({"kind": "video", "url": url,
                                  "mime": vchunk.get("mimeType")})
    return media

def grok_chat_http(prompt, model=MODEL_FAST, conv_file=None, fresh=False,
                   temporary=False):
    auth = load_auth()
    if not auth.get("cookies", {}).get("sso"):
        fail("no-auth", "Not logged in. Run: python grok.py --login "
                        "(or --import-cookies FILE)")
    conv = {} if fresh else load_conv(conv_file)
    client = GrokHTTP(auth)
    started = time.time()
    try:
        text, conv_id, resp_id = client.chat(
            prompt, model=model, temporary=temporary,
            conversation_id=conv.get("conversationId"),
            parent_response_id=conv.get("parentResponseId"))
    except GrokHTTPError as e:
        fail(e.code, e.msg)
    if conv_id:
        conv["conversationId"] = conv_id
        conv["url"] = f"{BASE_URL}/chat/{conv_id}"
    if resp_id:
        conv["parentResponseId"] = resp_id
    save_conv(conv_file, conv)
    return text, time.time() - started


# ---------------------------------------------------------------------------
# Full action catalog dispatcher (website /rest/ operations + app gRPC map).
# Catalog: catalog.json beside this file (284 web operations with methods,
# 274 further web paths whose method is not in the home bundles, 237 app
# gRPC methods across 33 services). Mapped 2026-12-23; see docs/BACKEND.md.
# ---------------------------------------------------------------------------
CATALOG_FILE = Path(__file__).resolve().parent / "catalog.json"
DESTRUCTIVE_RE = re.compile(
    r"(delete|remove|revoke|soft.?delete|unpublish|disconnect|clear|purge)",
    re.IGNORECASE)
STREAM_PATHS = ("/rest/app-chat/conversations/new",
                "/rest/suggestions/stream")

def load_catalog():
    if not CATALOG_FILE.exists():
        fail("no-catalog", f"catalog.json not found beside grok.py ({CATALOG_FILE})")
    return json.loads(CATALOG_FILE.read_text())

def find_operation(catalog, name):
    ops = catalog["web"]["operations"]
    exact = [o for o in ops if o.get("operation") == name]
    if exact:
        return exact[0]
    low = name.lower()
    hits = [o for o in ops if low in (o.get("operation") or "").lower()
            or low in o["path"].lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        fail("ambiguous", "Multiple matches: " + ", ".join(
            f"{h['method']} {h['path']} ({h.get('operation')})" for h in hits[:12]))
    fail("unknown-action", f"No operation matching {name!r}. "
                           "Run: python grok.py actions --search <text>")

def build_path(template, params):
    path = template
    for key in re.findall(r"\{([A-Za-z0-9_]+)\}", template):
        if key not in params:
            fail("missing-param", f"Path {template} needs --param {key}=...")
        path = path.replace("{" + key + "}",
                            urllib.request.quote(str(params[key]), safe=""))
    return path

def is_destructive(entry):
    return entry["method"] == "DELETE" or bool(
        DESTRUCTIVE_RE.search(entry.get("operation") or "")
        or DESTRUCTIVE_RE.search(entry["path"]))

def parse_kv(items):
    out = {}
    for item in items or []:
        if "=" not in item:
            fail("bad-arg", f"Expected key=value, got {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k] = json.loads(v)
        except Exception:
            out[k] = v
    return out

def parse_body_arg(value):
    if value is None:
        return None
    if value.startswith("@"):
        return json.loads(Path(value[1:]).read_text())
    return json.loads(value)

class _AnyResponse:
    pass

def request_any(client, method, path, body=None, query=None):
    """Like request_json but tolerates NDJSON streams and plain text."""
    if query:
        qs = "&".join(f"{urllib.request.quote(str(k))}="
                      f"{urllib.request.quote(str(v))}"
                      for k, v in query.items())
        path = path + ("&" if "?" in path else "?") + qs
    last = None
    for attempt in range(6):
        if attempt:
            time.sleep(0.4 * attempt)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE_URL + path, data=data,
                                     headers=client._headers(), method=method)
        try:
            with client._open(req) as r:
                text = r.read().decode("utf-8", "replace")
                ctype = r.headers.get("content-type", "") \
                    if hasattr(r, "headers") else ""
            break
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            raise GrokHTTPError(classify_http_error(e.code, text),
                                text[:300], e.code)
        except (urllib.error.URLError, http.client.HTTPException,
                ConnectionError, TimeoutError) as e:
            last = e
    else:
        raise GrokHTTPError("network", str(last)[:300])
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    lines = [l for l in text.splitlines() if l.strip()]
    parsed = []
    for line in lines:
        try:
            parsed.append(json.loads(line))
        except json.JSONDecodeError:
            return {"text": text[:4000]}
    return {"stream_events": parsed}

def call_entry(client, entry, params=None, query=None, body=None, yes=False):
    if is_destructive(entry) and not yes:
        fail("needs-yes", f"{entry['method']} {entry['path']} is destructive; "
                          "re-run with --yes to confirm")
    path = build_path(entry["path"], params or {})
    if entry["method"] == "POST" and (entry["path"] in STREAM_PATHS
                                      or entry["path"].endswith("/responses")):
        events = list(client.stream_chat(path, body or {}))
        return {"stream_events": events}
    return request_any(client, entry["method"], path, body=body, query=query)

SHORTCUTS = {
    # name: (operation, default body or None)
    "whoami": (None, None),  # special: /api/auth/session
    "settings": ("settingsGetUserSettings", None),
    "automations": ("automationsServiceListAutomations", None),
    "workspaces": ("workspaceRepositoryListWorkspaces", None),
    "assets": ("assetRepositoryListAssetMetadata", None),
    "voices": ("voiceListVoices", None),
    "subscriptions": ("subscriptionsGetSubscriptions", None),
    "usage": ("rateLimitsGetFreeUsageGates", None),
    "memory": ("chatGetMemory", None),
}

def run_catalog_command(argv):
    """Handle: actions | call | call-path | app | <shortcut> [args]"""
    cmd, rest = argv[0], argv[1:]
    catalog = load_catalog()
    if cmd == "actions":
        search, method = None, None
        it = iter(range(len(rest)))
        for i in it:
            if rest[i] == "--search" and i + 1 < len(rest):
                search = rest[i + 1].lower()
            elif rest[i] == "--method" and i + 1 < len(rest):
                method = rest[i + 1].upper()
        rows = []
        for o in catalog["web"]["operations"]:
            if method and o["method"] != method:
                continue
            hay = f"{o.get('operation') or ''} {o['path']}".lower()
            if search and search not in hay:
                continue
            rows.append(o)
        for o in rows:
            print(f"{o['method']:6} {o['path']}  {o.get('operation') or ''}")
        print(json.dumps({"ok": True, "shown": len(rows),
                          "total_operations": len(catalog["web"]["operations"]),
                          "unmapped_paths": len(catalog["web"]["unmapped_paths"])}))
        return
    if cmd == "app":
        search = rest[rest.index("--search") + 1].lower() \
            if "--search" in rest else None
        n = 0
        for svc, methods in catalog["app"]["grpc_services"].items():
            for m in methods:
                if search and search not in f"{svc}/{m}".lower():
                    continue
                print(f"{svc}/{m}")
                n += 1
        print(json.dumps({"ok": True, "shown": n,
                          "grpc_methods": catalog["app"]["grpc_method_count"],
                          "app_version": catalog["app"]["version"]}))
        return
    # call / call-path / shortcuts share option parsing
    params, query, body, yes = {}, {}, None, False
    positional = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--param":
            params.update(parse_kv([rest[i + 1]])); i += 2
        elif a == "--query":
            query.update(parse_kv([rest[i + 1]])); i += 2
        elif a == "--body":
            body = parse_body_arg(rest[i + 1]); i += 2
        elif a == "--yes":
            yes = True; i += 1
        else:
            positional.append(a); i += 1
    client = GrokHTTP()
    try:
        if cmd == "call":
            if not positional:
                fail("bad-arg", "Usage: grok.py call OPERATION [--param k=v] "
                                "[--query k=v] [--body JSON|@file] [--yes]")
            entry = find_operation(catalog, positional[0])
            result = call_entry(client, entry, params, query, body, yes)
        elif cmd == "call-path":
            if len(positional) < 2:
                fail("bad-arg", "Usage: grok.py call-path METHOD PATH [...]")
            entry = {"operation": None, "method": positional[0].upper(),
                     "path": positional[1]}
            result = call_entry(client, entry, params, query, body, yes)
        elif cmd == "suggestions":
            q = " ".join(positional)
            result = request_any(client, "POST", "/rest/suggestions/stream",
                                 body={"query": q, "acceptedTypes": [
                                     {"type": "SUGGESTION_TYPE_GROK_COMPLETION",
                                      "maxItems": 3}]})
        elif cmd in SHORTCUTS:
            op_name, default_body = SHORTCUTS[cmd]
            if op_name is None:
                result = client.session_status()
                if isinstance(result, dict) and "session" in result:
                    sess = result["session"] or {}
                    result = {"status": result.get("status"),
                              "email": sess.get("email"),
                              "givenName": sess.get("givenName")}
            else:
                entry = find_operation(catalog, op_name)
                result = call_entry(client, entry, params, query,
                                    body if body is not None else default_body,
                                    yes)
        else:
            fail("bad-arg", f"Unknown command {cmd!r}")
    except GrokHTTPError as e:
        fail(e.code, e.msg)
    print(json.dumps(result, ensure_ascii=False)[:20000])

CATALOG_COMMANDS = {"actions", "call", "call-path", "app", "suggestions"} \
    | set(SHORTCUTS)

def main():
    global _Q, _BRIEF
    
    parser = argparse.ArgumentParser(
        description="Grok Web CLI — browser-cookie auth for grok.com"
    )
    parser.add_argument("prompt", nargs="?", help="Prompt to send")
    parser.add_argument("-m", "--model", default=MODEL_FAST,
                        help=f"Model name (default: {MODEL_FAST}; see --models)")
    parser.add_argument("--backend", choices=["browser", "http"], default="browser",
                        help="browser = Playwright DOM (default); http = direct /rest/ backend")
    parser.add_argument("--http", action="store_true",
                        help="Shortcut for --backend http")
    parser.add_argument("--models", action="store_true",
                        help="List models via POST /rest/models (HTTP backend)")
    parser.add_argument("--list", action="store_true", dest="list_convs",
                        help="List conversations via GET /rest/app-chat/conversations")
    parser.add_argument("--rate-limits", action="store_true",
                        help="Show rate limits via POST /rest/rate-limits")
    parser.add_argument("--doctor", action="store_true",
                        help="Check session + backend reachability, classify auth state")
    parser.add_argument("--temporary", action="store_true",
                        help="HTTP backend: temporary (unsaved) conversation")
    parser.add_argument("--import-cookies", metavar="FILE",
                        help="Import a grok.com cookie jar (Netscape/JSON/Cookie header) you exported yourself")
    parser.add_argument("-c", "--conv", help="Conversation state file for multi-turn")
    parser.add_argument("--new", action="store_true", help="Start fresh conversation")
    parser.add_argument("-o", "--output", help="Write response to FILE (stdout gets JSON pointer)")
    parser.add_argument("--json", action="store_true", help="Full JSON output on stdout")
    parser.add_argument("--brief", action="store_true", help="Prepend 'Be concise.' for terse responses")
    parser.add_argument("-l", "--login", action="store_true", help="Open visible browser for interactive login")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress stderr progress messages")
    parser.add_argument("--save-auth", action="store_true", help="Re-extract cookies from Firefox profiles")
    
    if len(sys.argv) > 1 and sys.argv[1] in CATALOG_COMMANDS:
        run_catalog_command(sys.argv[1:])
        return
    args = parser.parse_args()
    _Q = args.quiet
    _BRIEF = args.brief
    
    if args.login:
        run_browser_login()
        print(json.dumps({"ok": True, "msg": "Login successful"}))
        return
    
    if args.import_cookies:
        cookies = parse_cookie_jar(Path(args.import_cookies).read_text())
        if not cookies.get("sso"):
            fail("no-auth", "No grok.com sso cookie in that jar.")
        save_auth_cookies(cookies)
        print(json.dumps({"ok": True, "msg": f"Imported {len(cookies)} cookies (names only): "
                          + ",".join(sorted(cookies))}))
        return

    if args.doctor or args.models or args.list_convs or args.rate_limits:
        client = GrokHTTP()
        try:
            if args.doctor:
                out = {"ok": True, "has_sso": bool(client.cookies.get("sso"))}
                try:
                    sess = client.session_status()
                    out["session_status"] = sess.get("status")
                except GrokHTTPError as e:
                    out["session_status"] = f"err:{e.code}"
                try:
                    m = client.models()
                    out["models_ok"] = True
                    out["defaultFreeModel"] = m.get("defaultFreeModel")
                except GrokHTTPError as e:
                    out["models_ok"] = False
                    out["models_err"] = e.code
                print(json.dumps(out, ensure_ascii=False))
            elif args.models:
                print(json.dumps(client.models(), ensure_ascii=False))
            elif args.list_convs:
                print(json.dumps(client.list_conversations(), ensure_ascii=False))
            else:
                print(json.dumps(client.rate_limits(args.model), ensure_ascii=False))
        except GrokHTTPError as e:
            fail(e.code, e.msg)
        return

    if args.save_auth:
        cookies = extract_firefox_cookies()
        if cookies:
            auth = {"cookies": cookies}
            AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
            AUTH_FILE.write_text(json.dumps(auth))
            print(json.dumps({"ok": True, "msg": f"Saved {len(cookies)} cookies"}))
        else:
            fail("no-auth", "No Grok cookies found. Sign in at grok.com in Firefox first, then retry.")
        return
    
    if not args.prompt:
        parser.print_help()
        sys.exit(1)
    
    try:
        if args.http or args.backend == "http":
            response_text, elapsed = grok_chat_http(
                args.prompt, model=args.model, conv_file=args.conv,
                fresh=args.new, temporary=args.temporary)
        else:
            response_text, elapsed = grok_chat(
                args.prompt, model=args.model,
                conv_file=args.conv, fresh=args.new)
    except SystemExit:
        raise
    except Exception as e:
        fail("error", str(e))
    
    code_blocks = response_text.count("```") // 2
    
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(response_text)
        size = out_path.stat().st_size
        print(json.dumps({
            "ok": True, "f": str(out_path), "s": size,
            "b": code_blocks, "m": args.model, "t": round(elapsed, 1),
        }, ensure_ascii=False))
    elif args.json:
        print(json.dumps({
            "ok": True, "text": response_text, "s": len(response_text),
            "b": code_blocks, "m": args.model, "t": round(elapsed, 1),
        }, ensure_ascii=False))
    else:
        print(response_text)


if __name__ == "__main__":
    main()
