from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import smtplib
import time
import urllib.parse
import uuid
from datetime import datetime
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings as app_settings
from app.database import Database

logger = logging.getLogger(__name__)

VALID_CHANNEL_TYPES = (
    "serverchan",
    "telegram",
    "discord",
    "dingtalk",
    "smtp",
    "bark",
    "qmsg",
    "gotify",
    "webhook",
)

CHANNEL_LABELS: Dict[str, str] = {
    "serverchan": "ServerChan",
    "telegram": "Telegram",
    "discord": "Discord",
    "dingtalk": "DingTalk",
    "smtp": "SMTP",
    "bark": "Bark",
    "qmsg": "Qmsg",
    "gotify": "Gotify",
    "webhook": "自定义 Webhook",
}


def normalize_channel(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ctype = str(raw.get("type") or "").strip().lower()
    if ctype not in VALID_CHANNEL_TYPES:
        return None
    cid = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:10]
    enabled = bool(raw.get("enabled", True))
    cfg_in = raw.get("config") if isinstance(raw.get("config"), dict) else {}

    def s(key: str, default: str = "") -> str:
        val = cfg_in.get(key)
        return str(val).strip() if val is not None else default

    def b(key: str, default: bool = False) -> bool:
        val = cfg_in.get(key)
        if val is None:
            return default
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() in ("1", "true", "yes", "on")

    if ctype == "serverchan":
        cfg = {"send_key": s("send_key")}
    elif ctype == "telegram":
        cfg = {
            "bot_token": s("bot_token"),
            "chat_id": s("chat_id"),
            "topic_id": s("topic_id"),
        }
    elif ctype == "discord":
        cfg = {
            "bot_token": s("bot_token"),
            "user_id": s("user_id"),
            "webhook_url": s("webhook_url"),
        }
    elif ctype == "dingtalk":
        cfg = {
            "access_token": s("access_token"),
            "secret": s("secret"),
        }
    elif ctype == "smtp":
        use_ssl = b("use_ssl", True)
        default_port = "465" if use_ssl else "587"
        cfg = {
            "use_ssl": use_ssl,
            "need_login": b("need_login", True),
            "host": s("host"),
            "port": s("port", default_port) or default_port,
            "sender": s("sender"),
            "recipient": s("recipient"),
            "username": s("username"),
            "password": s("password"),
        }
    elif ctype == "bark":
        cfg = {
            "server": s("server", "https://api.day.app") or "https://api.day.app",
            "device_key": s("device_key"),
        }
    elif ctype == "qmsg":
        cfg = {
            "server": s("server", "https://qmsg.zendee.cn") or "https://qmsg.zendee.cn",
            "key": s("key"),
            "user_qq": s("user_qq"),
            "bot_qq": s("bot_qq"),
        }
    elif ctype == "gotify":
        cfg = {
            "server_url": s("server_url"),
            "token": s("token"),
        }
    else:  # webhook
        cfg = {
            "preset": s("preset", "custom") or "custom",
            "url": s("url"),
            "headers": str(cfg_in.get("headers") or ""),
            "body_template": str(cfg_in.get("body_template") or ""),
        }

    return {"id": cid, "type": ctype, "enabled": enabled, "config": cfg}


def _json_escape_inner(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)[1:-1]


def _render_template(template: str, title: str, content: str, now_str: str, json_mode: bool = False) -> str:
    if json_mode:
        t = _json_escape_inner(title)
        c = _json_escape_inner(content)
        ts = _json_escape_inner(now_str)
    else:
        t, c, ts = title, content, now_str
    return (
        template.replace("{title}", t)
        .replace("{content}", c)
        .replace("{time}", ts)
    )


def _send_smtp_sync(cfg: Dict[str, Any], title: str, body: str) -> None:
    host = cfg.get("host", "").strip()
    if not host:
        raise ValueError("SMTP 服务器地址为空")
    port = int(str(cfg.get("port") or (465 if cfg.get("use_ssl") else 587)).strip())
    sender = cfg.get("sender", "").strip()
    recipient = cfg.get("recipient", "").strip()
    if not sender or not recipient:
        raise ValueError("SMTP 发件人和收件人不能为空")

    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(body, subtype="plain", charset="utf-8")

    use_ssl = bool(cfg.get("use_ssl", True))
    need_login = bool(cfg.get("need_login", True))
    username = (cfg.get("username") or "").strip() or sender
    password = (cfg.get("password") or "").strip()

    if use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            if need_login:
                server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls()
                server.ehlo()
            if need_login:
                server.login(username, password)
            server.send_message(msg)


class Notifier:
    """Multi-channel notification dispatcher (ServerChan, Telegram, Discord, DingTalk, SMTP, Bark, Qmsg, Gotify, Webhook)."""

    def __init__(self, db: Database):
        self.db = db

    def get_channels(self) -> List[Dict[str, Any]]:
        raw = self.db.get_setting("notify_channels", "")
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    out = [c for c in (normalize_channel(item) for item in parsed if isinstance(item, dict)) if c]
                    return out
            except Exception:
                logger.warning("Failed to parse notify_channels JSON")

        # Backward compatibility: migrate legacy Bark / Webhook URLs automatically on read
        migrated: List[Dict[str, Any]] = []
        legacy_bark = self.db.get_setting("notify_bark_url", "").strip()
        if legacy_bark:
            server = "https://api.day.app"
            device_key = legacy_bark
            m = re.match(r"^(https?://[^/]+)/(.+?)/?$", legacy_bark)
            if m:
                server = m.group(1)
                device_key = m.group(2)
            migrated.append(
                {
                    "id": "legacy-bark",
                    "type": "bark",
                    "enabled": True,
                    "config": {"server": server, "device_key": device_key},
                }
            )
        legacy_webhook = self.db.get_setting("notify_webhook_url", "").strip()
        if legacy_webhook:
            migrated.append(
                {
                    "id": "legacy-webhook",
                    "type": "webhook",
                    "enabled": True,
                    "config": {"preset": "custom", "url": legacy_webhook, "headers": "", "body_template": ""},
                }
            )
        return migrated

    def save_channels(self, channels: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized = [c for c in (normalize_channel(item) for item in channels if isinstance(item, dict)) if c]
        self.db.set_setting("notify_channels", json.dumps(normalized, ensure_ascii=False), encrypted=True)
        # Clear legacy single-channel keys once new list is explicitly saved
        self.db.delete_setting("notify_bark_url")
        self.db.delete_setting("notify_webhook_url")
        return normalized

    async def _send_one(
        self,
        client: httpx.AsyncClient,
        channel: Dict[str, Any],
        title: str,
        body: str,
        is_error: bool,
        now_str: str,
    ) -> Dict[str, Any]:
        ctype = channel["type"]
        cfg = channel.get("config") or {}
        label = CHANNEL_LABELS.get(ctype, ctype)

        try:
            if ctype == "serverchan":
                send_key = cfg.get("send_key", "").strip()
                if not send_key:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写发送密钥"}
                m = re.match(r"^sctp(\d+)t", send_key, flags=re.IGNORECASE)
                if m:
                    url = f"https://{m.group(1)}.push.ft07.com/send/{send_key}.send"
                else:
                    url = f"https://sctapi.ftqq.com/{send_key}.send"
                resp = await client.post(url, json={"title": title, "desp": body})
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": resp.status_code < 400, "status": resp.status_code}

            if ctype == "telegram":
                bot_token = cfg.get("bot_token", "").strip()
                chat_id = cfg.get("chat_id", "").strip()
                topic_id = cfg.get("topic_id", "").strip()
                if not bot_token or not chat_id:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写机器人 Token 或聊天 ID"}
                url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
                payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": f"{title}\n\n{body}"[:4096],
                }
                if topic_id.isdigit():
                    payload["message_thread_id"] = int(topic_id)
                resp = await client.post(url, json=payload)
                ok = resp.status_code < 400
                err = ""
                if not ok:
                    err = f"HTTP {resp.status_code}: {resp.text[:120]}"
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": ok, "status": resp.status_code, "error": err}

            if ctype == "discord":
                webhook_url = cfg.get("webhook_url", "").strip()
                bot_token = cfg.get("bot_token", "").strip()
                user_id = cfg.get("user_id", "").strip()
                content = f"**{title}**\n{body}"[:1990]
                if webhook_url:
                    resp = await client.post(webhook_url, json={"content": content})
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": resp.status_code < 400, "status": resp.status_code}
                if bot_token and user_id:
                    headers = {"Authorization": f"Bot {bot_token}"}
                    dm_resp = await client.post(
                        "https://discord.com/api/v10/users/@me/channels",
                        headers=headers,
                        json={"recipient_id": user_id},
                    )
                    if dm_resp.status_code >= 400:
                        return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "status": dm_resp.status_code, "error": "创建 Discord 私信通道失败"}
                    ch_id = (dm_resp.json() or {}).get("id")
                    msg_resp = await client.post(
                        f"https://discord.com/api/v10/channels/{ch_id}/messages",
                        headers=headers,
                        json={"content": content},
                    )
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": msg_resp.status_code < 400, "status": msg_resp.status_code}
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "请填写 Webhook URL，或同时填写机器人 Token 与用户 ID"}

            if ctype == "dingtalk":
                token = cfg.get("access_token", "").strip()
                secret = cfg.get("secret", "").strip()
                if not token:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写 Access Token"}
                if token.startswith("http://") or token.startswith("https://"):
                    url = token
                else:
                    url = f"https://oapi.dingtalk.com/robot/send?access_token={token}"
                if secret:
                    ts = str(round(time.time() * 1000))
                    sign_str = f"{ts}\n{secret}"
                    digest = hmac.new(secret.encode("utf-8"), sign_str.encode("utf-8"), digestmod=hashlib.sha256).digest()
                    sign = urllib.parse.quote_plus(base64.b64encode(digest))
                    sep = "&" if "?" in url else "?"
                    url = f"{url}{sep}timestamp={ts}&sign={sign}"
                md_text = f"### {title}\n\n" + body.replace("\n", "  \n")
                resp = await client.post(
                    url,
                    json={"msgtype": "markdown", "markdown": {"title": title, "text": md_text}},
                )
                ok = resp.status_code < 400
                err = ""
                if ok:
                    try:
                        j = resp.json()
                        if isinstance(j, dict) and j.get("errcode") not in (None, 0):
                            ok = False
                            err = str(j.get("errmsg") or f"errcode={j.get('errcode')}")
                    except Exception:
                        pass
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": ok, "status": resp.status_code, "error": err}

            if ctype == "smtp":
                await asyncio.to_thread(_send_smtp_sync, cfg, title, body)
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": True, "status": 200}

            if ctype == "bark":
                server = (cfg.get("server") or "https://api.day.app").strip().rstrip("/")
                device_key = cfg.get("device_key", "").strip()
                if not device_key:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写 Bark 发送密钥"}
                url = device_key.rstrip("/") if device_key.startswith(("http://", "https://")) else f"{server}/{device_key.lstrip('/')}"
                payload = {
                    "title": title,
                    "body": body,
                    "group": "CloudPulse",
                    "level": "timeSensitive" if is_error else "active",
                }
                resp = await client.post(url, json=payload)
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": resp.status_code < 400, "status": resp.status_code}

            if ctype == "qmsg":
                server = (cfg.get("server") or "https://qmsg.zendee.cn").strip().rstrip("/")
                key = cfg.get("key", "").strip()
                if not key:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写 Qmsg Key"}
                url = f"{server}/send/{key}"
                data: Dict[str, Any] = {"msg": f"{title}\n{body}"}
                if cfg.get("user_qq"):
                    data["qq"] = cfg["user_qq"]
                if cfg.get("bot_qq"):
                    data["bot"] = cfg["bot_qq"]
                resp = await client.post(url, data=data)
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": resp.status_code < 400, "status": resp.status_code}

            if ctype == "gotify":
                server_url = cfg.get("server_url", "").strip().rstrip("/")
                token = cfg.get("token", "").strip()
                if not server_url or not token:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写服务器 URL 或应用程序令牌"}
                url = f"{server_url}/message"
                resp = await client.post(
                    url,
                    headers={"X-Gotify-Key": token},
                    params={"token": token},
                    json={"title": title, "message": body, "priority": 8 if is_error else 5},
                )
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": resp.status_code < 400, "status": resp.status_code}

            if ctype == "webhook":
                url = cfg.get("url", "").strip()
                if not url:
                    return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": "未填写 Webhook URL"}
                headers: Dict[str, str] = {}
                raw_headers = str(cfg.get("headers") or "")
                for line in raw_headers.splitlines():
                    line = line.strip()
                    if not line or ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    k = k.strip()
                    v = _render_template(v.strip(), title, body, now_str, json_mode=False)
                    if k:
                        headers[k] = v

                tpl = str(cfg.get("body_template") or "").strip()
                if not tpl:
                    payload = {
                        "title": title,
                        "content": body,
                        "body": body,
                        "text": f"{title}\n{body}",
                        "time": now_str,
                        "level": "error" if is_error else "info",
                        "source": "CloudPulse",
                    }
                    resp = await client.post(url, headers=headers, json=payload)
                else:
                    looks_json = tpl.startswith("{") or tpl.startswith("[")
                    rendered = _render_template(tpl, title, body, now_str, json_mode=looks_json)
                    if looks_json:
                        try:
                            parsed = json.loads(rendered)
                            resp = await client.post(url, headers=headers, json=parsed)
                        except json.JSONDecodeError:
                            headers.setdefault("Content-Type", "application/json; charset=utf-8")
                            resp = await client.post(url, headers=headers, content=rendered.encode("utf-8"))
                    else:
                        headers.setdefault("Content-Type", "text/plain; charset=utf-8")
                        resp = await client.post(url, headers=headers, content=rendered.encode("utf-8"))
                ok = resp.status_code < 400
                err = ""
                if ok:
                    try:
                        rj = resp.json()
                        if isinstance(rj, dict) and rj.get("success") is False:
                            ok = False
                            err = str(rj.get("msg") or rj.get("message") or f"code={rj.get('code')}")
                    except Exception:
                        pass
                return {"id": channel["id"], "channel": ctype, "label": label, "ok": ok, "status": resp.status_code, "error": err}

            return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": f"不支持的推送类型: {ctype}"}
        except Exception as exc:
            logger.warning("Notification channel %s failed: %s", ctype, exc)
            return {"id": channel["id"], "channel": ctype, "label": label, "ok": False, "error": str(exc)}

    async def send(self, title: str, body: str, is_error: bool = False, force: bool = False) -> Dict[str, Any]:
        if not force:
            if is_error and not self.db.get_setting_bool("notify_on_error", True):
                return {"sent": False, "reason": "error_notifications_disabled"}
            if not is_error and not self.db.get_setting_bool("notify_on_success", False):
                return {"sent": False, "reason": "success_notifications_disabled"}

        channels = [c for c in self.get_channels() if c.get("enabled", True)]
        if not channels:
            return {"sent": False, "reason": "no_channel_configured"}

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        results: List[Dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=15.0, trust_env=app_settings.use_system_proxy) as client:
            for ch in channels:
                res = await self._send_one(client, ch, title, body, is_error, now_str)
                results.append(res)

        any_ok = any(r.get("ok") for r in results)
        return {"sent": True, "ok": any_ok, "results": results}
