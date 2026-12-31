import os
import re
import sys
import json
import html
import time
import random
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

# ----- AYARLAR -----
BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')
# Oyuncu ekleme/silme komutlarını yalnızca bu Telegram kullanıcısı verebilir.
# Tanımlı değilse CHAT_ID kullanılır (bota özelden yazılıyorsa chat id = kullanıcı id).
ADMIN_ID = (os.environ.get('TELEGRAM_ADMIN_ID') or CHAT_ID or "").strip()
ISSUE_RESULT_FILE = "issue_result.md"

SUPABASE_URL = (os.environ.get('SUPABASE_URL') or "").strip().rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = (
    os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
    or os.environ.get('SUPABASE_SECRET_KEY')
    or ""
).strip()

URL = "https://wosgiftcodes.com/"
REDEEM_URL = "https://wos-giftcode.centurygame.com/"
STATE_FILE = "seen_codes.json"
PLAYERS_FILE = "players.json"
HISTORY_FILE = "history.json"
DEFAULT_STATE = "2642"

MAX_INLINE_RETRIES = 2
MAX_TOTAL_ATTEMPTS = 5
MAX_RUN_HISTORY = 50
RETRY_WINDOW_HOURS = 72

RETRYABLE_STATUSES = {"rate_limit", "unknown", "error"}

STATUS_META = {
    "success": ("✅", "Başarılı!"),
    "used": ("ℹ️", "Kod zaten kullanılmış."),
    "same_type": ("ℹ️", "Aynı türden başka bir kod zaten kullanılmış."),
    "player_error": ("❌", "Oyuncu ID veya State bilgisi hatalı."),
    "code_error": ("⚠️", "Kod geçersiz, süresi dolmuş veya limiti dolmuş."),
    "account_ineligible": ("🚫", "Hesap bu kodun şartlarını karşılamıyor."),
    "rate_limit": ("⏳", "Sunucu yoğun / hız limiti (tekrar denenecek)."),
    "captcha_required": ("🧩", "Doğrulama (captcha) istendi — manuel giriş gerekli."),
    "unknown": ("⚠️", "Sonuç net sınıflandırılamadı (tekrar denenecek)."),
    "error": ("❌", "Form/bağlantı hatası (tekrar denenecek)."),
}

# Sayfa üzerinden giden fetch/XHR cevaplarını yakalamak için yalnızca okuma amaçlı izleyici
NET_HOOK_SCRIPT = r"""
if (!window.__wosHookInstalled) {
    window.__wosHookInstalled = true;
    window.__wosNetLog = [];

    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
        window.fetch = function(...args) {
            const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
            return origFetch.apply(this, args).then(response => {
                try {
                    const clone = response.clone();
                    clone.text().then(text => {
                        window.__wosNetLog.push({
                            type: 'fetch',
                            url: String(url),
                            status: response.status,
                            body: text.slice(0, 2000),
                            ts: Date.now()
                        });
                    }).catch(() => {});
                } catch (e) {}
                return response;
            });
        };
    }

    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function(method, url) {
        this.__wosUrl = String(url || '');
        return origOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function() {
        this.addEventListener('loadend', function() {
            try {
                window.__wosNetLog.push({
                    type: 'xhr',
                    url: this.__wosUrl || '',
                    status: this.status,
                    body: String(this.responseText || '').slice(0, 2000),
                    ts: Date.now()
                });
            } catch (e) {}
        });
        return origSend.apply(this, arguments);
    };
} else {
    window.__wosNetLog = [];
}
"""

VISIBLE_FEEDBACK_SCRIPT = r"""
const selectors = [
    '.message_modal', '.modal_content', '.exchange_modal', '.dialog_content',
    '.el-message', '.el-message-box__message', '.ant-message', '.van-toast',
    '.toast', '.popup', '.alert', '[role="dialog"]', '[role="alert"]',
    '[class*="modal"]', '[class*="toast"]', '[class*="message"]',
    '[class*="dialog"]', '[class*="popup"]', '[class*="tip"]'
];
const texts = [];
const seen = new Set();
for (const sel of selectors) {
    let nodes = [];
    try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
    for (const el of nodes) {
        const style = window.getComputedStyle(el);
        if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
            continue;
        }
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        const txt = (el.innerText || '').trim();
        if (txt && txt.length >= 2 && txt.length <= 500 && !seen.has(txt)) {
            seen.add(txt);
            texts.push(txt);
        }
    }
}
return {
    feedback: texts,
    bodyText: (document.body && document.body.innerText ? document.body.innerText : '').trim(),
    netLog: Array.isArray(window.__wosNetLog) ? window.__wosNetLog.slice() : []
};
"""


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None


# ----- TELEGRAM FONKSİYONLARI -----
def send_telegram_message(message, chat_id=None):
    chat_id = chat_id or CHAT_ID
    if not BOT_TOKEN or not chat_id:
        print("Telegram API bilgileri eksik, mesaj gönderilmedi.")
        return False

    send_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    # Telegram 4096 karakter limiti için güvenli bölme
    chunks = []
    if len(message) <= 3900:
        chunks = [message]
    else:
        current = []
        length = 0
        for line in message.splitlines():
            if length + len(line) + 1 > 3900 and current:
                chunks.append("\n".join(current))
                current = [line]
                length = len(line)
            else:
                current.append(line)
                length += len(line) + 1
        if current:
            chunks.append("\n".join(current))

    ok = True
    for chunk in chunks:
        params = {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "HTML"
        }
        try:
            res = requests.post(send_url, data=params, timeout=20)
            if not res.ok:
                print(f"Telegram HTTP {res.status_code}: {res.text[:200]}")
                ok = False
        except Exception as e:
            print(f"Telegram mesaj hatası: {e}")
            ok = False
    return ok


# ----- SUPABASE REST İSTEMCİSİ -----
def use_supabase():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def sb_headers(extra=None):
    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Content-Type": "application/json",
    }
    # Modern sb_secret_... anahtarları yalnızca apikey başlığında gider; eski JWT service_role için Bearer da eklenir
    if SUPABASE_SERVICE_ROLE_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {SUPABASE_SERVICE_ROLE_KEY}"
    if extra:
        headers.update(extra)
    return headers


def sb_request(method, path, params=None, payload=None, extra_headers=None):
    url = f"{SUPABASE_URL}/rest/v1/{path.lstrip('/')}"
    res = requests.request(
        method,
        url,
        headers=sb_headers(extra_headers),
        params=params,
        json=payload,
        timeout=30,
    )
    if not res.ok:
        raise RuntimeError(f"Supabase {method} {path} HTTP {res.status_code}: {res.text[:250]}")
    if res.text and res.text.strip():
        try:
            return res.json()
        except Exception:
            return res.text
    return None


def sb_sync_active_site_codes(current_codes):
    if not use_supabase() or not current_codes:
        return
    now = utc_now_iso()
    # Mevcut tüm kodlarda on_site=false yap, sonra aktif olanları true yap
    sb_request("PATCH", "codes", params={"on_site": "eq.true"}, payload={"on_site": False})
    existing = sb_request("GET", "codes", params={"select": "code"}) or []
    existing_set = {row["code"] for row in existing}
    to_update = [c for c in current_codes if c in existing_set]
    for c in to_update:
        sb_request(
            "PATCH",
            "codes",
            params={"code": f"eq.{c}"},
            payload={"on_site": True, "last_seen_at": now},
        )


def sb_upsert_code(code, source="scraped", on_site=True, first_seen_at=None, last_seen_at=None):
    if not use_supabase():
        return
    now = utc_now_iso()
    row = {
        "code": code,
        "source": source if source in ("scraped", "manual", "retry", "legacy") else "scraped",
        "on_site": bool(on_site),
        "first_seen_at": first_seen_at or now,
        "last_seen_at": last_seen_at or now,
    }
    sb_request(
        "POST",
        "codes",
        params={"on_conflict": "code"},
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )


def sb_upsert_redemption(code, pid, rec):
    if not use_supabase():
        return
    row = {
        "code": code,
        "player_id": pid,
        "nickname": rec.get("nickname", pid),
        "state": rec.get("state", ""),
        "status": rec.get("status", "unknown"),
        "reason": rec.get("reason", ""),
        "raw_message": rec.get("raw_message", ""),
        "api_response": rec.get("api_response"),
        "attempts": int(rec.get("attempts", 1)),
        "retry_pending": bool(rec.get("retry_pending", False)),
        "updated_at": rec.get("updated_at") or utc_now_iso(),
    }
    sb_request(
        "POST",
        "redemptions",
        params={"on_conflict": "code,player_id"},
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )


def sb_insert_run(run_entry):
    if not use_supabase():
        return
    row = {
        "trigger": run_entry.get("trigger", "scheduled"),
        "started_at": run_entry.get("started_at") or utc_now_iso(),
        "finished_at": run_entry.get("finished_at") or utc_now_iso(),
        "scraped_codes": list(run_entry.get("scraped_codes") or []),
        "processed_codes": list(run_entry.get("processed_codes") or []),
        "retried_count": int(run_entry.get("retried_count") or 0),
        "summary": run_entry.get("summary") or {},
    }
    sb_request(
        "POST",
        "runs",
        payload=[row],
        extra_headers={"Prefer": "return=minimal"},
    )


# ----- VERİ YÖNETİMİ -----
def load_players():
    if use_supabase():
        try:
            rows = sb_request(
                "GET",
                "players",
                params={"select": "player_id,nickname,state,active,note", "order": "created_at.asc,player_id.asc"},
            ) or []
            return [
                {
                    "player_id": str(r["player_id"]).strip(),
                    "state": str(r.get("state") or DEFAULT_STATE).strip(),
                    "nickname": str(r.get("nickname") or r["player_id"]).strip(),
                    "active": bool(r.get("active", True)),
                    "note": str(r.get("note") or "").strip(),
                }
                for r in rows
                if r.get("player_id")
            ]
        except Exception as e:
            print(f"Supabase oyuncu okuma hatası: {e}")
            return []

    if os.path.exists(PLAYERS_FILE):
        try:
            with open(PLAYERS_FILE, "r", encoding="utf-8") as f:
                raw_players = json.load(f)
                players = []

                if isinstance(raw_players, list):
                    for entry in raw_players:
                        if isinstance(entry, str):
                            player_id = entry.strip()
                            if player_id:
                                players.append({
                                    "player_id": player_id,
                                    "state": DEFAULT_STATE,
                                    "nickname": player_id,
                                    "active": True,
                                    "note": ""
                                })
                        elif isinstance(entry, dict):
                            player_id = str(entry.get("player_id") or entry.get("pid") or entry.get("id") or "").strip()
                            state = str(entry.get("state") or DEFAULT_STATE).strip()
                            nickname = str(entry.get("nickname") or entry.get("name") or player_id).strip()
                            active = entry.get("active", True)
                            if isinstance(active, str):
                                active = active.strip().lower() not in ("false", "0", "no", "pasif")
                            else:
                                active = bool(active)
                            note = str(entry.get("note") or "").strip()
                            if player_id:
                                players.append({
                                    "player_id": player_id,
                                    "state": state,
                                    "nickname": nickname or player_id,
                                    "active": active,
                                    "note": note
                                })

                return players
        except Exception:
            return []
    return []


def get_active_players(players):
    return [p for p in players if p.get("active", True)]


def load_seen_codes():
    if use_supabase():
        try:
            rows = sb_request("GET", "codes", params={"select": "code"}) or []
            return [r["code"] for r in rows if r.get("code")]
        except Exception as e:
            print(f"Supabase kod okuma hatası: {e}")
            return []

    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def save_seen_codes(codes):
    if use_supabase():
        if not codes:
            return
        now = utc_now_iso()
        rows = [
            {"code": c, "source": "scraped", "on_site": True, "first_seen_at": now, "last_seen_at": now}
            for c in codes
        ]
        sb_request(
            "POST",
            "codes",
            params={"on_conflict": "code"},
            payload=rows,
            extra_headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
        )
        return

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(codes, f, indent=4, ensure_ascii=False)
        f.write("\n")


def save_players(players):
    data = [
        {
            "nickname": p["nickname"],
            "player_id": p["player_id"],
            "state": p["state"],
            "active": bool(p.get("active", True)),
            "note": str(p.get("note") or "").strip(),
        }
        for p in players
    ]
    if use_supabase():
        existing = sb_request("GET", "players", params={"select": "player_id"}) or []
        existing_ids = {str(r["player_id"]) for r in existing}
        new_ids = {p["player_id"] for p in data}

        if data:
            sb_request(
                "POST",
                "players",
                params={"on_conflict": "player_id"},
                payload=data,
                extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
            )
        for removed_id in existing_ids - new_ids:
            sb_request("DELETE", "players", params={"player_id": f"eq.{removed_id}"})
        return

    with open(PLAYERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")


def load_history(seen_codes=None):
    if use_supabase():
        try:
            code_rows = sb_request("GET", "codes", params={"select": "*"}) or []
            redemption_rows = sb_request("GET", "redemptions", params={"select": "*"}) or []
            run_rows = sb_request(
                "GET",
                "runs",
                params={"select": "*", "order": "started_at.desc", "limit": str(MAX_RUN_HISTORY)},
            ) or []

            codes_map = {}
            active_site = []
            for row in code_rows:
                c = row["code"]
                if row.get("on_site"):
                    active_site.append(c)
                codes_map[c] = {
                    "first_seen_at": row.get("first_seen_at"),
                    "last_seen_at": row.get("last_seen_at"),
                    "source": row.get("source") or "scraped",
                    "on_site": bool(row.get("on_site", False)),
                    "results": {},
                }

            for r in redemption_rows:
                c = r["code"]
                pid = r["player_id"]
                if c not in codes_map:
                    codes_map[c] = {
                        "first_seen_at": r.get("updated_at"),
                        "last_seen_at": r.get("updated_at"),
                        "source": "scraped",
                        "on_site": False,
                        "results": {},
                    }
                codes_map[c]["results"][pid] = {
                    "nickname": r.get("nickname") or pid,
                    "state": r.get("state") or "",
                    "status": r.get("status") or "unknown",
                    "reason": r.get("reason") or "",
                    "raw_message": r.get("raw_message") or "",
                    "api_response": r.get("api_response"),
                    "attempts": int(r.get("attempts") or 1),
                    "updated_at": r.get("updated_at"),
                    "retry_pending": bool(r.get("retry_pending", False)),
                }

            runs = list(reversed(run_rows))
            return {
                "version": 1,
                "updated_at": utc_now_iso(),
                "active_site_codes": active_site,
                "runs": runs,
                "codes": codes_map,
                "_new_runs": [],
            }
        except Exception as e:
            print(f"Supabase geçmiş okuma hatası: {e}")

    history = None
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    history = loaded
        except Exception:
            history = None

    if not history:
        history = {
            "version": 1,
            "updated_at": utc_now_iso(),
            "active_site_codes": [],
            "runs": [],
            "codes": {},
        }

    history.setdefault("version", 1)
    history.setdefault("active_site_codes", [])
    history.setdefault("runs", [])
    history.setdefault("codes", {})

    if seen_codes:
        for code in seen_codes:
            if code not in history["codes"]:
                history["codes"][code] = {
                    "first_seen_at": None,
                    "last_seen_at": None,
                    "source": "legacy",
                    "on_site": False,
                    "results": {},
                }
    return history


def save_history(history):
    history["updated_at"] = utc_now_iso()
    if use_supabase():
        for run_entry in history.get("_new_runs") or []:
            sb_insert_run(run_entry)
        history["_new_runs"] = []
        return

    if len(history.get("runs", [])) > MAX_RUN_HISTORY:
        history["runs"] = history["runs"][-MAX_RUN_HISTORY:]
    clean = {k: v for k, v in history.items() if not k.startswith("_")}
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2, ensure_ascii=False)
        f.write("\n")


def append_run(history, run_entry):
    history.setdefault("runs", []).append(run_entry)
    history.setdefault("_new_runs", []).append(run_entry)


def ensure_code_entry(history, code, source="scraped", on_site=True):
    now = utc_now_iso()
    codes_map = history.setdefault("codes", {})
    if code not in codes_map:
        codes_map[code] = {
            "first_seen_at": now,
            "last_seen_at": now,
            "source": source,
            "on_site": bool(on_site),
            "results": {},
        }
    else:
        entry = codes_map[code]
        if not entry.get("first_seen_at"):
            entry["first_seen_at"] = now
        entry["last_seen_at"] = now
        if on_site:
            entry["on_site"] = True
        if entry.get("source") == "legacy" and source != "legacy":
            entry["source"] = source
        entry.setdefault("results", {})
    if use_supabase():
        entry = codes_map[code]
        sb_upsert_code(
            code,
            source=entry.get("source", source),
            on_site=entry.get("on_site", on_site),
            first_seen_at=entry.get("first_seen_at"),
            last_seen_at=entry.get("last_seen_at"),
        )
    return codes_map[code]


def record_redeem_result(history, code, player, outcome, source="scraped", on_site=True):
    entry = ensure_code_entry(history, code, source=source, on_site=on_site)
    pid = player["player_id"]
    prev = entry["results"].get(pid) or {}
    attempts = int(prev.get("attempts", 0)) + int(outcome.get("attempts_delta", 1))
    status = outcome.get("status", "unknown")
    retry_pending = (status in RETRYABLE_STATUSES) and (attempts < MAX_TOTAL_ATTEMPTS)

    rec = {
        "nickname": player.get("nickname", pid),
        "state": player.get("state", ""),
        "status": status,
        "reason": outcome.get("reason", ""),
        "raw_message": outcome.get("raw_message", ""),
        "api_response": outcome.get("api_response"),
        "attempts": attempts,
        "updated_at": utc_now_iso(),
        "retry_pending": retry_pending,
    }
    entry["results"][pid] = rec
    if use_supabase():
        sb_upsert_redemption(code, pid, rec)
    return rec


def get_pending_retries(history, players, active_site_codes=None, code_filter="", player_filter=""):
    """Tekrar denenmesi gereken (retry_pending) kod -> [oyuncu] haritasını döndürür."""
    active_by_id = {p["player_id"]: p for p in get_active_players(players)}
    active_site_set = set(active_site_codes or [])
    cutoff = datetime.now(timezone.utc) - timedelta(hours=RETRY_WINDOW_HOURS)
    pending = {}

    for code, code_data in (history.get("codes") or {}).items():
        if code_filter and code != code_filter:
            continue
        results = code_data.get("results") or {}
        first_seen = parse_iso_utc(code_data.get("first_seen_at"))
        is_recent = (first_seen is None) or (first_seen >= cutoff)
        is_live = (code in active_site_set) or bool(code_data.get("on_site"))
        if not code_filter and not (is_live or is_recent):
            continue

        for pid, res in results.items():
            if player_filter and pid != player_filter:
                continue
            if pid not in active_by_id:
                continue
            if not res.get("retry_pending"):
                continue
            if int(res.get("attempts", 0)) >= MAX_TOTAL_ATTEMPTS:
                continue
            pending.setdefault(code, []).append(active_by_id[pid])

    return pending


def upsert_player(players, pid, state, nickname="", active=None, note=None):
    """Oyuncu ekler; ID zaten varsa state/nickname/active/note günceller.
    Dönüş: (mesaj, yeni_oyuncu_dict | None, değişti_mi)"""
    pid = str(pid).strip()
    state = str(state).strip()
    nickname = str(nickname or "").strip() or pid

    if not pid.isdigit():
        return f"❌ Geçersiz Player ID: {html.escape(pid)} (sadece rakam olmalı)", None, False
    if not state.isdigit():
        return f"❌ Geçersiz State: {html.escape(state)} (sadece rakam olmalı)", None, False

    for p in players:
        if p["player_id"] == pid:
            new_active = p.get("active", True) if active is None else bool(active)
            new_note = p.get("note", "") if note is None else str(note).strip()
            if (
                p["state"] == state
                and p["nickname"] == nickname
                and p.get("active", True) == new_active
                and p.get("note", "") == new_note
            ):
                return f"ℹ️ {html.escape(nickname)} ({pid}) zaten listede, değişiklik yok.", None, False
            p["state"] = state
            p["nickname"] = nickname
            p["active"] = new_active
            p["note"] = new_note
            return f"✏️ {html.escape(nickname)} ({pid}) güncellendi. State: {state}", None, True

    new_player = {
        "nickname": nickname,
        "player_id": pid,
        "state": state,
        "active": True if active is None else bool(active),
        "note": "" if note is None else str(note).strip(),
    }
    players.append(new_player)
    return f"✅ {html.escape(nickname)} ({pid}, state {state}) eklendi.", new_player, True


def set_player_active(players, pid, active):
    pid = str(pid).strip()
    for p in players:
        if p["player_id"] == pid:
            if p.get("active", True) == bool(active):
                durum = "aktif" if active else "pasif"
                return f"ℹ️ {html.escape(p['nickname'])} ({pid}) zaten {durum}.", False
            p["active"] = bool(active)
            durum = "aktif edildi ✅" if active else "pasife alındı ⏸️"
            return f"🔄 {html.escape(p['nickname'])} ({pid}) {durum}.", True
    return f"❌ {html.escape(pid)} ID'li oyuncu listede yok.", False


def remove_player(players, pid):
    """Dönüş: (mesaj, değişti_mi)"""
    pid = str(pid).strip()
    for i, p in enumerate(players):
        if p["player_id"] == pid:
            players.pop(i)
            return f"🗑️ {html.escape(p['nickname'])} ({pid}) silindi.", True
    return f"❌ {html.escape(pid)} ID'li oyuncu listede yok.", False


def format_player_list(players):
    active_count = len(get_active_players(players))
    lines = [f"👥 <b>Oyuncular ({active_count} aktif / {len(players)} toplam):</b>"]
    for p in players:
        badge = "🟢" if p.get("active", True) else "⏸️"
        note_str = f" — <i>{html.escape(p['note'])}</i>" if p.get("note") else ""
        lines.append(f"{badge} {html.escape(p['nickname'])} — <code>{p['player_id']}</code> (state {p['state']}){note_str}")
    return "\n".join(lines)


def scrape_codes():
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        res = requests.get(URL, headers=headers, timeout=30)
        res.raise_for_status()

        soup = BeautifulSoup(res.text, 'html.parser')
        scraped_codes = []
        seen = set()

        tbody = soup.find('tbody')
        rows = tbody.find_all('tr') if tbody else soup.find_all('tr')
        for row in rows:
            first_td = row.find('td')
            if first_td and first_td.text.strip():
                code = first_td.text.strip()
                if code not in seen:
                    seen.add(code)
                    scraped_codes.append(code)

        return scraped_codes
    except Exception as e:
        print(f"Scrape Hatası: {e}")
        return []


# ----- SELENIUM FONKSİYONLARI -----
def setup_driver():
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("window-size=1920,1080")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )

    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=options)
    driver.set_page_load_timeout(30)
    return driver


def get_first_visible_element(driver, xpaths, timeout=12):
    locator = (By.XPATH, " | ".join(xpaths))
    return WebDriverWait(driver, timeout).until(EC.visibility_of_element_located(locator))


def click_first_clickable(driver, xpaths, timeout=12):
    locator = (By.XPATH, " | ".join(xpaths))
    return WebDriverWait(driver, timeout).until(EC.element_to_be_clickable(locator)).click()


def fill_input_reliably(driver, element, value):
    """SPA (Vue/React) input'larının değer değişimini kesin algılaması için temizleyip doldurur."""
    element.click()
    element.clear()
    element.send_keys(Keys.CONTROL, "a")
    element.send_keys(Keys.BACKSPACE)
    element.send_keys(value)
    current = (element.get_attribute("value") or "").strip()
    if current != value:
        driver.execute_script(
            """
            const el = arguments[0], val = arguments[1];
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(el, val);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            """,
            element,
            value,
        )


def parse_api_responses(net_log):
    """Yakalanan fetch/XHR kayıtlarından en anlamlı redeem/player API JSON cevabını ayıklar."""
    parsed_list = []
    for entry in net_log or []:
        url = str(entry.get("url") or "")
        status = entry.get("status")
        body = str(entry.get("body") or "").strip()
        if not body:
            continue
        data = None
        if body.startswith("{") or body.startswith("["):
            try:
                data = json.loads(body)
            except Exception:
                data = None
        if isinstance(data, dict) and any(k in data for k in ("err_code", "msg", "code", "message")):
            priority = 0
            lower_url = url.lower()
            if any(k in lower_url for k in ("gift", "cdk", "exchange", "redeem")):
                priority = 3
            elif "player" in lower_url or "role" in lower_url:
                priority = 2
            elif "captcha" in lower_url:
                priority = 1
            parsed_list.append((priority, {
                "url": url,
                "http_status": status,
                "code": data.get("code"),
                "err_code": data.get("err_code"),
                "msg": data.get("msg") or data.get("message") or "",
            }))
        elif status and status >= 400:
            parsed_list.append((1, {
                "url": url,
                "http_status": status,
                "code": None,
                "err_code": None,
                "msg": f"HTTP {status}",
            }))

    if not parsed_list:
        return None
    # En yüksek öncelikli ve en son gelen cevabı seç
    parsed_list.sort(key=lambda item: item[0])
    return parsed_list[-1][1]


def diff_visible_text(before_text, after_text):
    before_lines = {line.strip() for line in (before_text or "").splitlines() if line.strip()}
    new_lines = []
    for line in (after_text or "").splitlines():
        clean = line.strip()
        if clean and clean not in before_lines and clean not in new_lines:
            new_lines.append(clean)
    return " | ".join(new_lines[:6])


def classify_redeem_result(page_text, api_response=None):
    """Siteden gelen görünür mesajı ve API cevabını ayrıntılı olarak sınıflandırır.
    Eski kullanım uyumluluğu için yalnızca string de kabul eder; detaylı dict döndüren
    classify_redeem_detailed() üzerinden çalışır."""
    return classify_redeem_detailed(page_text, api_response=api_response)["status"]


def classify_redeem_detailed(visible_text="", api_response=None):
    """Görünür modal/toast metni ve yakalanan API JSON cevabına göre
    {status, reason, raw_message, global_dead} döndürür."""
    api = api_response if isinstance(api_response, dict) else {}
    api_msg = str(api.get("msg") or "").strip()
    api_err = api.get("err_code")
    api_code = api.get("code")
    http_status = api.get("http_status")

    visible_clean = re.sub(r"\s+", " ", str(visible_text or "")).strip()
    raw_parts = []
    if visible_clean:
        raw_parts.append(visible_clean[:300])
    if api_msg or api_err is not None:
        api_desc = f"API: {api_msg}" if api_msg else "API"
        if api_err is not None:
            api_desc += f" (err_code={api_err})"
        if api_desc not in raw_parts:
            raw_parts.append(api_desc)
    raw_message = " — ".join(raw_parts)

    combined = f"{visible_clean} {api_msg}".lower().strip()
    api_msg_norm = api_msg.upper().rstrip(".")

    # 1. HTTP hız limiti / sunucu hatası
    if http_status in (429, 502, 503, 504):
        return {
            "status": "rate_limit",
            "reason": f"Sunucu geçici hata / hız limiti döndürdü (HTTP {http_status}).",
            "raw_message": raw_message or f"HTTP {http_status}",
            "global_dead": False,
        }

    # 2. Metin tabanlı sınıflandırma (görünür modal/toast + API msg) ÖNCELİKLİDİR
    # Böylece sayısal err_code tahminleri gerçek mesajı asla ezemez.
    if any(k in combined for k in [
        "timeout retry",
        "server busy",
        "system busy",
        "too many requests",
        "too frequent",
        "frequent operation",
        "frequently",
        "try again later",
        "please wait",
        "network error",
        "request timeout",
    ]):
        return {
            "status": "rate_limit",
            "reason": "Sunucu yoğun veya çok sık istek engeli — tekrar denenecek.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in ["same type exchange", "same type of gift", "similar gift code", "same batch"]):
        return {
            "status": "same_type",
            "reason": "Bu hesap aynı seri/türden başka bir kodu zaten kullanmış.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in [
        "already claimed, unable to claim again",
        "already claimed",
        "already redeemed",
        "already received",
        "already used",
        "have claimed",
    ]):
        return {
            "status": "used",
            "reason": "Bu hesap bu kodu daha önce kullanmış.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in [
        "character info is incorrect",
        "please confirm and try again",
        "role not found",
        "player not found",
        "user not exist",
        "id is incorrect",
        "does not match",
    ]):
        return {
            "status": "player_error",
            "reason": "Oyuncu ID veya State bilgisi hatalı.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in [
        "captcha",
        "verification code error",
        "enter verification code",
        "security verification",
    ]):
        return {
            "status": "captcha_required",
            "reason": "Sitede doğrulama (captcha) istendi — manuel giriş gerekli.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in [
        "furnace",
        "vip",
        "level",
        "not eligible",
        "does not meet",
        "meet the requirements",
        "only available",
        "specific region",
        "region restriction",
        "channel",
        "state restriction",
        "new player",
    ]):
        return {
            "status": "account_ineligible",
            "reason": "Hesap bu kodun şartlarını (Fırın seviyesi / VIP / bölge / state) karşılamıyor.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if any(k in combined for k in ["time error", "expired", "has ended", "not started", "not yet valid", "out of date"]):
        return {
            "status": "code_error",
            "reason": "Kodun süresi dolmuş veya henüz başlamamış.",
            "raw_message": raw_message,
            "global_dead": True,
        }

    if any(k in combined for k in [
        "redemption limit",
        "claim limit",
        "usage limit",
        "limit reached",
        "reach limit",
        "fully claimed",
        "out of stock",
    ]):
        return {
            "status": "code_error",
            "reason": "Kodun toplam kullanım limiti dolmuş.",
            "raw_message": raw_message,
            "global_dead": True,
        }

    if any(k in combined for k in ["cdk not found", "incorrect code", "invalid code", "gift code does not exist", "invalid"]):
        return {
            "status": "code_error",
            "reason": "Kod geçersiz veya bulunamadı.",
            "raw_message": raw_message,
            "global_dead": True,
        }

    if any(k in combined for k in [
        "success",
        "congratulations",
        "başarılı",
        "redeemed",
        "claim the rewards",
        "sent to your mail",
        "in-game mail",
    ]) or (api_msg_norm == "RECEIVED" and api_code == 0):
        return {
            "status": "success",
            "reason": "Ödül başarıyla kullanıldı.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    if api_msg_norm == "RECEIVED" and api_code not in (None, 0):
        return {
            "status": "used",
            "reason": "Bu hesap bu kodu daha önce kullanmış (RECEIVED).",
            "raw_message": raw_message,
            "global_dead": False,
        }

    # 3. Sayısal Century Games API err_code yedek kontrolü (metin eşleşmediyse)
    if api_err is not None:
        try:
            err_int = int(api_err)
        except Exception:
            err_int = None

        if err_int == 20000:
            return {
                "status": "success",
                "reason": "Ödül başarıyla kullanıldı.",
                "raw_message": raw_message,
                "global_dead": False,
            }
        if err_int == 40008:
            return {
                "status": "used",
                "reason": "Bu hesap bu kodu daha önce kullanmış.",
                "raw_message": raw_message,
                "global_dead": False,
            }
        if err_int == 40011:
            return {
                "status": "same_type",
                "reason": "Bu hesap aynı seri/türden başka bir kodu zaten kullanmış (SAME TYPE EXCHANGE).",
                "raw_message": raw_message,
                "global_dead": False,
            }
        if err_int in (40004, 40009):
            return {
                "status": "rate_limit",
                "reason": "Sunucu yoğun / zaman aşımı (TIMEOUT RETRY).",
                "raw_message": raw_message,
                "global_dead": False,
            }
        if err_int == 40003:
            return {
                "status": "player_error",
                "reason": "Oyuncu ID veya State bilgisi hatalı / karakter bulunamadı.",
                "raw_message": raw_message,
                "global_dead": False,
            }
        if err_int == 40007:
            return {
                "status": "code_error",
                "reason": "Kodun süresi dolmuş veya henüz aktif değil (TIME ERROR).",
                "raw_message": raw_message,
                "global_dead": True,
            }
        if err_int == 40014:
            return {
                "status": "code_error",
                "reason": "Kod geçersiz veya bulunamadı (CDK NOT FOUND).",
                "raw_message": raw_message,
                "global_dead": True,
            }
        if err_int == 40005:
            return {
                "status": "code_error",
                "reason": "Kodun genel kullanım limiti dolmuş.",
                "raw_message": raw_message,
                "global_dead": True,
            }
        if err_int in (40100, 40101, 40103):
            return {
                "status": "captcha_required",
                "reason": "Doğrulama (captcha) istendi — otomatik atlandı.",
                "raw_message": raw_message,
                "global_dead": False,
            }

    if "used" in combined:
        return {
            "status": "code_error",
            "reason": "Kod kullanılmış veya kullanım limiti dolmuş olabilir.",
            "raw_message": raw_message,
            "global_dead": False,
        }

    return {
        "status": "unknown",
        "reason": "Siteden beklenmeyen veya okunamayan cevap alındı.",
        "raw_message": raw_message or "(Ekranda/API cevabında mesaj görünmedi)",
        "global_dead": False,
    }


def wait_for_redeem_feedback(driver, before_text, timeout=12.0, poll_interval=0.3):
    """Tıklama sonrası modal/toast metni veya yakalanan API cevabı belirene kadar bekler."""
    deadline = time.time() + timeout
    best_visible = ""
    best_api = None
    api_seen_at = None

    while time.time() < deadline:
        try:
            snap = driver.execute_script(VISIBLE_FEEDBACK_SCRIPT) or {}
        except Exception:
            snap = {}

        feedback_texts = snap.get("feedback") or []
        body_text = snap.get("bodyText") or ""
        net_log = snap.get("netLog") or []

        api_resp = parse_api_responses(net_log)
        if api_resp:
            best_api = api_resp
            if api_seen_at is None:
                api_seen_at = time.time()

        # Önce tıklama öncesi ekranda olmayan yeni modal/toast metinleri, yoksa body diff
        before_norm = (before_text or "").lower()
        new_feedback = [t for t in feedback_texts if t.lower() not in before_norm]
        diff_text = diff_visible_text(before_text, body_text)
        candidate = " | ".join(new_feedback) if new_feedback else diff_text
        if diff_text and not any(diff_text.lower() in t.lower() for t in new_feedback):
            candidate = f"{candidate} | {diff_text}".strip(" |") if candidate else diff_text

        if candidate:
            best_visible = candidate

        # Hem modal metni hem API cevabı geldiyse hemen çık
        if best_visible and best_api:
            break
        # API cevabı geldiyse modalın çizilmesi için kısa (0.8s) süre ver, sonra çık
        if best_api and api_seen_at and (time.time() - api_seen_at) >= 0.8:
            break
        # Sadece net sınıflandırılabilir bir görünür mesaj geldiyse de çık
        if best_visible and classify_redeem_detailed(best_visible)["status"] != "unknown":
            break

        time.sleep(poll_interval)

    return best_visible, best_api


def attempt_single_redeem(driver, code, player):
    """Tek bir oyuncu için tek bir redeem denemesi yapar ve detaylı sonuç dict döndürür."""
    pid = player["player_id"]
    state = player.get("state", "").strip()

    if not state:
        return {
            "status": "player_error",
            "reason": "State bilgisi eksik, atlandı.",
            "raw_message": "State boş",
            "api_response": None,
            "global_dead": False,
        }

    driver.get(REDEEM_URL)

    id_input = get_first_visible_element(driver, [
        "//input[@placeholder='Player ID']",
        "//input[contains(@placeholder, 'Player ID')]",
        "//input[contains(@placeholder, 'Oyuncu')]",
    ])
    # Sayfa hazır olduktan hemen sonra ağ gözlemcisini bağla
    try:
        driver.execute_script(NET_HOOK_SCRIPT)
    except Exception:
        pass

    fill_input_reliably(driver, id_input, pid)

    state_input = get_first_visible_element(driver, [
        "//input[@placeholder='State']",
        "//input[contains(@placeholder, 'State')]",
        "//input[contains(@placeholder, 'State/Region')]",
    ])
    fill_input_reliably(driver, state_input, state)

    code_input = get_first_visible_element(driver, [
        "//input[@placeholder='Enter Gift Code']",
        "//input[contains(@placeholder, 'Gift Code')]",
        "//input[contains(@placeholder, 'Hediye')]",
    ])
    fill_input_reliably(driver, code_input, code)

    time.sleep(0.4)
    try:
        before_text = driver.execute_script("return (document.body && document.body.innerText) || '';") or ""
    except Exception:
        before_text = ""

    click_first_clickable(driver, [
        "//div[contains(@class, 'exchange_btn') and not(contains(@class, 'disabled'))]",
        "//button[contains(@class, 'exchange_btn') and not(contains(@class, 'disabled'))]",
        "//div[contains(@class, 'exchange_btn') and contains(., 'Confirm') and not(contains(@class, 'disabled'))]",
        "//button[contains(., 'Confirm') and not(contains(@class, 'disabled'))]",
    ])

    visible_msg, api_resp = wait_for_redeem_feedback(driver, before_text, timeout=12.0)
    classified = classify_redeem_detailed(visible_msg, api_response=api_resp)
    classified["api_response"] = api_resp
    return classified


def format_result_line(player, outcome):
    nickname = html.escape(player.get("nickname", player["player_id"]).strip() or player["player_id"])
    status = outcome.get("status", "unknown")
    icon, default_reason = STATUS_META.get(status, ("⚠️", "Bilinmeyen sonuç."))
    reason = outcome.get("reason") or default_reason
    raw = (outcome.get("raw_message") or "").strip()

    # Başarılı/normal kullanılmış haricinde ham mesajı da göster ki kullanıcı sebebi net görsün
    if status in ("unknown", "rate_limit", "account_ineligible", "code_error", "error") and raw:
        short_raw = raw[:140] + ("…" if len(raw) > 140 else "")
        return f"{icon} {nickname}: {html.escape(reason)} <i>[{html.escape(short_raw)}]</i>"
    return f"{icon} {nickname}: {html.escape(reason)}"


def format_compact_report(code, players, outcomes, history=None):
    """Telegram kalabalığını önleyen özet rapor oluşturur:
    - Başarılı / zaten kullanılmış hesapları tek satırda özetler.
    - Yalnızca başarısız / sorunlu hesapların adını ve kendi sebebini listeler."""
    total = len(players)
    if total == 0:
        return "ℹ️ İşlenecek hesap yok."

    if total == 1:
        p = players[0]
        outcome = outcomes.get(p["player_id"]) or {"status": "unknown", "reason": "Sonuç alınamadı."}
        body = format_result_line(p, outcome)
    else:
        success_list = []
        used_list = []
        problem_list = []

        for p in players:
            pid = p["player_id"]
            outcome = outcomes.get(pid) or {"status": "unknown", "reason": "Sonuç alınamadı."}
            st = outcome.get("status", "unknown")
            if st == "success":
                success_list.append((p, outcome))
            elif st in ("used", "same_type"):
                used_list.append((p, outcome))
            else:
                problem_list.append((p, outcome))

        ok_total = len(success_list) + len(used_list)
        parts = []

        if not problem_list:
            if len(success_list) == total:
                parts.append(f"✅ Tüm hesaplarda ({total}/{total}) kod başarıyla kullanıldı!")
            elif len(used_list) == total:
                parts.append(f"ℹ️ Tüm hesaplarda ({total}/{total}) kod zaten kullanılmış.")
            else:
                parts.append(
                    f"✅ Tüm hesaplarda tamamlandı ({len(success_list)} yeni kullanım, {len(used_list)} zaten kullanılmış)."
                )
        elif ok_total == 0:
            unique_reasons = {o.get("reason") or "" for _, o in problem_list}
            all_code_err = all(o.get("status") == "code_error" for _, o in problem_list)
            if all_code_err and len(unique_reasons) == 1:
                only_reason = next(iter(unique_reasons)) or "Kod geçersiz veya süresi dolmuş."
                parts.append(f"⚠️ Hiçbir hesapta kullanılamadı (0/{total}): {html.escape(only_reason)}")
            else:
                parts.append(f"⚠️ <b>Hiçbir hesapta kullanılamadı (0/{total}):</b>")
                for p, o in problem_list:
                    parts.append("• " + format_result_line(p, o))
        else:
            if len(used_list) == 0:
                parts.append(f"✅ Diğer {ok_total} hesapta kod başarıyla kullanıldı.")
            elif len(success_list) == 0:
                parts.append(f"ℹ️ Diğer {ok_total} hesapta kod zaten kullanılmış.")
            else:
                parts.append(
                    f"✅ Diğer {ok_total} hesapta tamamlandı ({len(success_list)} yeni, {len(used_list)} zaten kullanılmış)."
                )
            parts.append(f"\n⚠️ <b>Kullanılamayanlar ({len(problem_list)}):</b>")
            for p, o in problem_list:
                parts.append("• " + format_result_line(p, o))

        body = "\n".join(parts)

    pending_after = 0
    if history is not None:
        code_results = ((history.get("codes") or {}).get(code) or {}).get("results") or {}
        pending_after = sum(
            1 for p in players if (code_results.get(p["player_id"]) or {}).get("retry_pending")
        )
    if pending_after:
        body += f"\n\n🔁 <i>{pending_after} hesap bir sonraki çalışmada otomatik tekrar denenecek.</i>"

    return body


def auto_redeem(code, players, driver=None, history=None, source="scraped", on_site=True, max_retries=MAX_INLINE_RETRIES):
    """Verilen kodu oyuncular için dener.
    Geriye dönük uyumluluk için Telegram satır listesi döndürür;
    history verilirse her oyuncunun detaylı sonucunu history içine yazar."""
    lines, _ = auto_redeem_detailed(
        code,
        players,
        driver=driver,
        history=history,
        source=source,
        on_site=on_site,
        max_retries=max_retries,
    )
    return lines


def auto_redeem_detailed(code, players, driver=None, history=None, source="scraped", on_site=True, max_retries=MAX_INLINE_RETRIES):
    """Detaylı redeem akışı. Dönüş: (telegram_satirlari, outcomes_dict[pid -> outcome])."""
    results = []
    outcomes = {}
    owns_driver = driver is None
    if owns_driver:
        driver = setup_driver()

    consecutive_global_dead = 0
    dead_reason = ""

    try:
        for idx, player in enumerate(players):
            pid = player["player_id"]

            # Kod genel olarak geçersiz / süresi dolmuşsa kalan hesapları boşuna zorlama
            if consecutive_global_dead >= 2:
                outcome = {
                    "status": "code_error",
                    "reason": dead_reason or "Kod genel olarak geçersiz/süresi dolmuş (önceki hesaplarda doğrulandı).",
                    "raw_message": "Erken durdurma: önceki hesaplarda kod geçersiz/süresi dolmuş döndü.",
                    "api_response": None,
                    "attempts_delta": 1,
                    "global_dead": True,
                }
                outcomes[pid] = outcome
                if history is not None:
                    record_redeem_result(history, code, player, outcome, source=source, on_site=on_site)
                results.append(format_result_line(player, outcome))
                continue

            outcome = None
            attempts_used = 0
            for attempt in range(max_retries + 1):
                attempts_used += 1
                try:
                    outcome = attempt_single_redeem(driver, code, player)
                except Exception as e:
                    err_text = str(e).splitlines()[0][:200]
                    outcome = {
                        "status": "error",
                        "reason": "Form doldurma/gönderme hatası.",
                        "raw_message": err_text,
                        "api_response": None,
                        "global_dead": False,
                    }

                status = outcome["status"]
                print(
                    f"[{code}] {player.get('nickname', pid)} ({pid}) deneme {attempt + 1}/{max_retries + 1}: "
                    f"{status} | {outcome.get('raw_message', '')[:120]}"
                )

                if status not in RETRYABLE_STATUSES:
                    break

                if attempt < max_retries:
                    backoff = (attempt + 1) * 6 + random.uniform(0.5, 2.0)
                    print(f"[{code}] {pid} geçici durum ({status}), {backoff:.1f}s sonra tekrar denenecek...")
                    time.sleep(backoff)

            outcome["attempts_delta"] = attempts_used
            outcomes[pid] = outcome

            if outcome.get("global_dead"):
                consecutive_global_dead += 1
                dead_reason = outcome.get("reason", "")
            else:
                consecutive_global_dead = 0

            if history is not None:
                record_redeem_result(history, code, player, outcome, source=source, on_site=on_site)

            results.append(format_result_line(player, outcome))

            # Hız limitine takılmamak için oyuncular arasında kısa nefes alma süresi
            if idx < len(players) - 1:
                time.sleep(random.uniform(0.8, 1.4))

    finally:
        if owns_driver and driver is not None:
            driver.quit()

    return results, outcomes


def redeem_active_codes_for(player, skip_codes=(), history=None, driver=None):
    """Sitede listelenen (aktif) kodları yalnızca verilen oyuncu için dener.
    seen_codes.json'a dokunmaz. Telegram'a rapor gönderir, rapor metnini döndürür."""
    report, _ = redeem_active_codes_detailed(player, skip_codes=skip_codes, history=history, driver=driver)
    return report


def redeem_active_codes_detailed(player, skip_codes=(), history=None, driver=None):
    """Aktif kodları verilen oyuncu için dener; (rapor_metni, outcomes_by_code) döndürür."""
    nickname = html.escape(player["nickname"])
    scraped = scrape_codes()
    if history is not None and scraped:
        history["active_site_codes"] = scraped
    codes = [c for c in scraped if c not in skip_codes]
    if not codes:
        report = f"🆕 <b>{nickname}</b> için denenecek aktif kod yok."
        send_telegram_message(report)
        return report, {}

    owns_driver = driver is None
    if owns_driver:
        driver = setup_driver()

    lines = []
    outcomes_by_code = {}
    try:
        for code in codes:
            result, outcomes = auto_redeem_detailed(
                code, [player], driver=driver, history=history, source="scraped", on_site=True
            )
            outcomes_by_code[code] = outcomes
            lines.append(f"<code>{html.escape(code)}</code>: " + " ".join(result))
    finally:
        if owns_driver and driver is not None:
            driver.quit()

    report = f"🆕 <b>{nickname} için aktif kodlar ({len(codes)}):</b>\n\n" + "\n".join(lines)
    send_telegram_message(report)
    return report, outcomes_by_code


# ----- TELEGRAM KOMUTLARI -----
HELP_TEXT = (
    "🤖 <b>Komutlar</b>\n"
    "/ekle &lt;player_id&gt; &lt;state&gt; [nick] — oyuncu ekle/güncelle\n"
    "/sil &lt;player_id&gt; — oyuncu sil\n"
    "/aktif &lt;player_id&gt; — oyuncuyu aktifleştir\n"
    "/pasif &lt;player_id&gt; — oyuncuyu geçici durdur\n"
    "/liste — oyuncuları listele\n\n"
    "Komutlar bir sonraki saatlik çalışmada işlenir."
)


def telegram_api(method, **params):
    try:
        res = requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", params=params, timeout=30)
        data = res.json()
        if not data.get("ok"):
            print(f"Telegram {method} hatası: {data.get('description')}")
            return None
        return data.get("result")
    except Exception as e:
        print(f"Telegram {method} hatası: {e}")
        return None


def handle_command(text, players):
    """Tek bir komutu işler. Dönüş: (cevap, yeni_oyuncu | None, değişti_mi)"""
    parts = text.split()
    cmd = parts[0][1:].split("@")[0].lower()
    args = parts[1:]

    if cmd == "ekle":
        if len(args) < 2:
            return "❌ Kullanım: /ekle &lt;player_id&gt; &lt;state&gt; [nick]", None, False
        return upsert_player(players, args[0], args[1], " ".join(args[2:]))
    if cmd == "sil":
        if len(args) != 1:
            return "❌ Kullanım: /sil &lt;player_id&gt;", None, False
        msg, changed = remove_player(players, args[0])
        return msg, None, changed
    if cmd == "aktif":
        if len(args) != 1:
            return "❌ Kullanım: /aktif &lt;player_id&gt;", None, False
        msg, changed = set_player_active(players, args[0], True)
        return msg, None, changed
    if cmd == "pasif":
        if len(args) != 1:
            return "❌ Kullanım: /pasif &lt;player_id&gt;", None, False
        msg, changed = set_player_active(players, args[0], False)
        return msg, None, changed
    if cmd == "liste":
        return format_player_list(players), None, False
    if cmd in ("yardim", "yardım", "help", "start"):
        return HELP_TEXT, None, False
    return None, None, False


def process_telegram_commands():
    """Bota gelen komutları okur, players.json'u günceller, cevap verir.
    Dönüş: bu çalışmada yeni eklenen oyuncular."""
    if not BOT_TOKEN or not ADMIN_ID:
        return []

    updates = telegram_api("getUpdates", timeout=0, allowed_updates='["message"]')
    if not updates:
        return []

    players = load_players()
    new_players = []
    changed_any = False

    for update in updates:
        message = update.get("message") or {}
        text = (message.get("text") or "").strip()
        sender_id = str((message.get("from") or {}).get("id", ""))
        chat_id = (message.get("chat") or {}).get("id")

        if not text.startswith("/") or sender_id != ADMIN_ID:
            continue

        reply, new_player, changed = handle_command(text, players)
        if changed:
            changed_any = True
        if new_player:
            new_players.append(new_player)
        if reply:
            send_telegram_message(reply, chat_id=chat_id)

    if changed_any:
        save_players(players)

    telegram_api("getUpdates", offset=updates[-1]["update_id"] + 1, timeout=0)

    current_ids = {p["player_id"] for p in players}
    return [p for p in new_players if p["player_id"] in current_ids]


# ----- GITHUB ISSUE FORMU -----
def parse_issue_form(body):
    """GitHub issue formunun markdown gövdesini {başlık: değer} sözlüğüne çevirir."""
    fields = {}
    for section in re.split(r"^###\s+", body or "", flags=re.MULTILINE)[1:]:
        label, _, value = section.partition("\n")
        value = value.strip()
        if value == "_No response_":
            value = ""
        fields[label.strip().lower().replace("̇", "")] = value
    return fields


def handle_issue():
    """'Oyuncu ekle/sil' issue'sunu işler; sonucu issue_result.md'ye yazar."""
    fields = parse_issue_form(os.environ.get("ISSUE_BODY", ""))
    action = fields.get("işlem", "").lower()
    pid = fields.get("player id", "")
    state = fields.get("state", "")
    nickname = fields.get("nickname", "")

    players = load_players()
    new_player = None
    changed = False

    if action.startswith("ekle"):
        if not state:
            msg = "❌ Ekleme için State zorunlu."
        else:
            msg, new_player, changed = upsert_player(players, pid, state, nickname)
    elif action.startswith("sil"):
        msg, changed = remove_player(players, pid)
    else:
        msg = f"❌ Bilinmeyen işlem: {html.escape(action) or '(boş)'}"

    ok = not msg.startswith("❌")
    if changed:
        save_players(players)

    send_telegram_message(f"📝 <b>GitHub issue:</b> {msg}")
    report = ""
    if new_player:
        history = load_history(load_seen_codes())
        report = redeem_active_codes_for(new_player, history=history)
        save_history(history)

    def to_markdown(text):
        text = re.sub(r"</?b>", "**", text)
        text = re.sub(r"</?i>", "_", text)
        text = re.sub(r"</?code>", "`", text)
        return html.unescape(text)

    body = to_markdown(msg)
    if report:
        body += "\n\n" + to_markdown(report)
    with open(ISSUE_RESULT_FILE, "w", encoding="utf-8") as f:
        f.write(body + "\n")

    print(body)
    if not ok:
        sys.exit(1)


# ----- ÇALIŞMA ÖZETİ & DİSPATCH MODLARI -----
def summarize_outcomes(outcomes_by_code):
    counts = {"success": 0, "used": 0, "retryable": 0, "failed": 0}
    for outcomes in outcomes_by_code.values():
        for outcome in outcomes.values():
            st = outcome.get("status", "unknown")
            if st == "success":
                counts["success"] += 1
            elif st in ("used", "same_type"):
                counts["used"] += 1
            elif st in RETRYABLE_STATUSES:
                counts["retryable"] += 1
            else:
                counts["failed"] += 1
    return counts


def run_manual_redeem(code, player_id, players, seen_codes, history, started_at):
    code = (code or "").strip()
    if not code:
        print("Manuel redeem için kod belirtilmedi.")
        return

    if player_id:
        targets = [p for p in players if p["player_id"] == player_id]
        if not targets:
            print(f"Oyuncu bulunamadı: {player_id}")
            return
    else:
        targets = get_active_players(players)
        if not targets:
            print("Aktif oyuncu bulunamadı.")
            return

    scope_label = html.escape(targets[0]["nickname"]) if player_id else f"{len(targets)} aktif oyuncu"
    send_telegram_message(
        f"🎯 <b>Manuel Kod Denemesi</b>\n"
        f"👉 <code>{html.escape(code)}</code> ({scope_label})\n\n"
        f"⏳ <b>İşlem başlatıldı...</b>"
    )

    _, outcomes = auto_redeem_detailed(code, targets, history=history, source="manual", on_site=code in history.get("active_site_codes", []))
    summary_text = format_compact_report(code, targets, outcomes, history=history)
    send_telegram_message(f"🔔 <b>Manuel Rapor ({html.escape(code)}):</b>\n\n{summary_text}")

    if not player_id and code not in seen_codes:
        seen_codes.append(code)
        save_seen_codes(seen_codes)

    append_run(history, {
        "id": started_at,
        "trigger": "manual_redeem",
        "started_at": started_at,
        "finished_at": utc_now_iso(),
        "scraped_codes": [],
        "processed_codes": [code],
        "retried_count": 0,
        "summary": summarize_outcomes({code: outcomes}),
    })
    save_history(history)


def run_retry_failed(code_filter, player_filter, players, history, started_at):
    code_filter = (code_filter or "").strip()
    player_filter = (player_filter or "").strip()

    # Hem kod hem oyuncu belirtilmişse zorunlu tekil tekrar deneme yap
    if code_filter and player_filter:
        targets = [p for p in players if p["player_id"] == player_filter]
        if not targets:
            print(f"Oyuncu bulunamadı: {player_filter}")
            return
        pending = {code_filter: targets}
    else:
        current_codes = scrape_codes()
        if current_codes:
            history["active_site_codes"] = current_codes
        pending = get_pending_retries(
            history,
            players,
            active_site_codes=history.get("active_site_codes"),
            code_filter=code_filter,
            player_filter=player_filter,
        )

    if not pending:
        print("Tekrar denenecek bekleyen kayıt yok.")
        return

    driver = setup_driver()
    outcomes_by_code = {}
    report_blocks = []
    retried_count = 0
    try:
        for code, target_players in pending.items():
            retried_count += len(target_players)
            _, outcomes = auto_redeem_detailed(
                code,
                target_players,
                driver=driver,
                history=history,
                source="retry",
                on_site=code in history.get("active_site_codes", []),
            )
            outcomes_by_code[code] = outcomes
            summary_text = format_compact_report(code, target_players, outcomes, history=history)
            report_blocks.append(f"<code>{html.escape(code)}</code>:\n{summary_text}")
    finally:
        driver.quit()

    send_telegram_message("🔁 <b>Tekrar Deneme Raporu:</b>\n\n" + "\n\n".join(report_blocks))

    append_run(history, {
        "id": started_at,
        "trigger": "manual_retry",
        "started_at": started_at,
        "finished_at": utc_now_iso(),
        "scraped_codes": [],
        "processed_codes": list(pending.keys()),
        "retried_count": retried_count,
        "summary": summarize_outcomes(outcomes_by_code),
    })
    save_history(history)


def run_catchup_player(player_id, players, history, started_at):
    player_id = (player_id or "").strip()
    targets = [p for p in players if p["player_id"] == player_id]
    if not targets:
        print(f"Catch-up için oyuncu bulunamadı: {player_id}")
        return
    player = targets[0]
    _, outcomes_by_code = redeem_active_codes_detailed(player, history=history)
    append_run(history, {
        "id": started_at,
        "trigger": "catchup_player",
        "started_at": started_at,
        "finished_at": utc_now_iso(),
        "scraped_codes": history.get("active_site_codes", []),
        "processed_codes": list(outcomes_by_code.keys()),
        "retried_count": 0,
        "summary": summarize_outcomes(outcomes_by_code),
    })
    save_history(history)


# ----- ANA İSKELET -----
def main():
    started_at = utc_now_iso()
    dispatch_action = (os.environ.get("DISPATCH_ACTION") or "auto").strip().lower()
    dispatch_code = (os.environ.get("DISPATCH_CODE") or "").strip()
    dispatch_player_id = (os.environ.get("DISPATCH_PLAYER_ID") or "").strip()
    dispatch_source = (os.environ.get("DISPATCH_SOURCE") or "").strip().lower()
    github_event = (os.environ.get("GITHUB_EVENT_NAME") or "").strip().lower()

    source_label = "Supabase" if use_supabase() else "Yerel JSON"
    print(f"Whiteout Survival Otomatik Bot Başladı... (mod: {dispatch_action}, kaynak: {source_label})")

    players = load_players()
    seen_codes = load_seen_codes()
    history = load_history(seen_codes)

    if dispatch_action == "redeem_code":
        run_manual_redeem(dispatch_code, dispatch_player_id, players, seen_codes, history, started_at)
        return
    if dispatch_action == "retry_failed":
        run_retry_failed(dispatch_code, dispatch_player_id, players, history, started_at)
        return
    if dispatch_action == "catchup_player":
        run_catchup_player(dispatch_player_id, players, history, started_at)
        return

    # --- STANDART OTOMATİK AKIŞ ---
    added_players = process_telegram_commands()
    players = load_players()
    if not players:
        print("Oyuncu listesi boş! Lütfen players.json dosyasını kontrol edin.")
        return

    active_players = get_active_players(players)
    if not active_players:
        print("Aktif oyuncu yok! En az bir oyuncuyu aktif yapın.")
        return

    if any(not player.get("state", "").strip() for player in active_players):
        print("Bazı kayıtlar için State bilgisi eksik. players.json içine state ekleyin.")

    prev_site_codes = list(history.get("active_site_codes") or [])
    current_codes = scrape_codes()
    if current_codes:
        history["active_site_codes"] = current_codes
        active_set = set(current_codes)
        for code_key, code_data in history.get("codes", {}).items():
            code_data["on_site"] = code_key in active_set
        if use_supabase():
            sb_sync_active_site_codes(current_codes)
    else:
        print("Sayfada hiç kod bulunamadı.")

    new_codes = [c for c in current_codes if c not in seen_codes]
    pending_retries = get_pending_retries(history, players, active_site_codes=current_codes)
    # Yeni kodlar zaten aşağıda işleneceği için retry listesinden çıkar
    for c in new_codes:
        pending_retries.pop(c, None)

    outcomes_by_code = {}
    retried_count = 0
    needs_browser = bool(new_codes or pending_retries or added_players)

    if needs_browser:
        driver = setup_driver()
        try:
            # 1. Yeni kodları tüm aktif oyuncular için dene
            if new_codes:
                print(f"{len(new_codes)} yeni kod bulundu: {new_codes}")
                for code in new_codes:
                    msg_start = (
                        f"🎁 <b>Yeni Kod Bulundu!</b>\n"
                        f"👉 <code>{html.escape(code)}</code>\n\n"
                        f"⏳ <b>{len(active_players)} aktif hesap için kullanım başlatıldı...</b>"
                    )
                    send_telegram_message(msg_start)

                    _, outcomes = auto_redeem_detailed(
                        code, active_players, driver=driver, history=history, source="scraped", on_site=True
                    )
                    outcomes_by_code[code] = outcomes

                    summary_text = format_compact_report(code, active_players, outcomes, history=history)
                    msg_end = f"🔔 <b>Rapor ({html.escape(code)}):</b>\n\n{summary_text}"
                    send_telegram_message(msg_end)

                    seen_codes.append(code)
                save_seen_codes(seen_codes)
            else:
                print("Sitede yeni kod yok.")

            # 2. Önceki çalışmalardan kalan retry_pending (belirsiz / hız limiti) kayıtları otomatik tekrar dene
            if pending_retries:
                retry_blocks = []
                for code, target_players in pending_retries.items():
                    retried_count += len(target_players)
                    print(f"[Tekrar Deneme] {code} -> {[p['nickname'] for p in target_players]}")
                    _, outcomes = auto_redeem_detailed(
                        code, target_players, driver=driver, history=history, source="retry", on_site=code in current_codes
                    )
                    outcomes_by_code[code] = outcomes
                    summary_text = format_compact_report(code, target_players, outcomes, history=history)
                    retry_blocks.append(f"<code>{html.escape(code)}</code>:\n{summary_text}")

                send_telegram_message(
                    "🔁 <b>Otomatik Tekrar Deneme Raporu:</b>\n\n" + "\n\n".join(retry_blocks)
                )

            # 3. Telegram'dan yeni eklenen oyunculara aktif kodları dene
            for player in added_players:
                redeem_active_codes_for(player, skip_codes=new_codes, history=history, driver=driver)
        finally:
            driver.quit()
    else:
        print("Sitede yeni kod ve bekleyen tekrar deneme yok.")

    # Supabase modunda her saatlik cron kontrolünü kaydet ki panelde canlı takip edilebilsin.
    # Yerel JSON modunda yalnızca anlamlı değişiklikte kaydet.
    site_codes_changed = bool(current_codes and set(current_codes) != set(prev_site_codes))
    had_activity = bool(
        use_supabase() or new_codes or pending_retries or added_players or site_codes_changed or not os.path.exists(HISTORY_FILE)
    )
    if had_activity:
        if dispatch_source == "panel":
            auto_trigger = "manual_auto"
        elif github_event == "schedule":
            auto_trigger = "github_schedule"
        else:
            auto_trigger = "cron"

        append_run(history, {
            "id": started_at,
            "trigger": auto_trigger,
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "scraped_codes": current_codes,
            "processed_codes": list(outcomes_by_code.keys()),
            "retried_count": retried_count,
            "summary": summarize_outcomes(outcomes_by_code),
        })
        save_history(history)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "issue":
        handle_issue()
    else:
        main()
