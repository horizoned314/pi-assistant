#!/usr/bin/env python3
"""Telegram bot: text/voice prompt -> local calendar commands (allowlisted chat)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import command_handler  # noqa: E402
from sync_ics import ROOT, atomic_write_json, load_env  # noqa: E402

API_BASE = "https://api.telegram.org"
MAX_VOICE_BYTES = 8 * 1024 * 1024


class TelegramError(RuntimeError):
    pass


def _split_message(text: str, parse_mode: str | None = None, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    if parse_mode:
        sep = "\n\n━━━━━━━━━━━━━━\n\n"
        out, cur = [], ""
        for part in text.split(sep):
            cand = f"{cur}{sep}{part}" if cur else part
            if cur and len(cand) > limit:
                out.append(cur)
                cur = part
            else:
                cur = cand
        if cur:
            out.append(cur)
        return out
    return [text[i:i + limit] for i in range(0, len(text), limit)]


class TelegramAPI:
    def __init__(self, token: str, timeout: float = 35.0):
        self._token = token
        self.timeout = timeout

    def call(self, method: str, params: dict | None = None, timeout: float | None = None):
        url = f"{API_BASE}/bot{self._token}/{method}"
        data = urllib.parse.urlencode(params or {}).encode() if params is not None else None
        req = urllib.request.Request(
            url, data=data, headers={"User-Agent": "edge-assistant/1.0"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            raise TelegramError(f"{method} HTTP {exc.code}") from None
        except Exception as exc:
            raise TelegramError(f"{method} {type(exc).__name__}") from None
        if not isinstance(payload, dict) or not payload.get("ok"):
            raise TelegramError(f"{method} not ok")
        return payload.get("result")

    def send_message(self, chat_id: str, text: str, reply_markup: dict | None = None,
                     parse_mode: str | None = None) -> None:
        params = {"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": "true"}
        if reply_markup:
            params["reply_markup"] = json.dumps(reply_markup)
        if parse_mode:
            params["parse_mode"] = parse_mode
        self.call("sendMessage", params)

    def download_file(self, file_path: str, dest: Path, max_bytes: int = MAX_VOICE_BYTES) -> None:
        quoted = urllib.parse.quote(file_path, safe="/")
        url = f"{API_BASE}/file/bot{self._token}/{quoted}"
        try:
            with urllib.request.urlopen(url, timeout=30) as resp, open(dest, "wb") as out:
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise TelegramError("file too large")
                    out.write(chunk)
        except TelegramError:
            raise
        except urllib.error.HTTPError as exc:
            raise TelegramError(f"download HTTP {exc.code}") from None
        except Exception as exc:
            raise TelegramError(f"download {type(exc).__name__}") from None


class TelegramBot:
    def __init__(
        self,
        api,
        env,
        chat_id: str,
        calendar_path: str | Path | None = None,
        state_path: str | Path | None = None,
        drop_pending: bool = True,
    ):
        self.api = api
        self.env = env
        self.chat_id = str(chat_id).strip()
        self.calendar_path = calendar_path
        self.state_path = Path(state_path) if state_path else None
        self.drop_pending = drop_pending
        self._stt = None
        self.history: list[tuple[str, str]] = []  # recent turns for the LLM (RAM only)
        self._last_msg = 0.0

    def _load_offset(self):
        if self.state_path is None:
            return None
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("offset"), int):
                return data["offset"]
        except Exception:
            pass
        return None

    def _save_offset(self, offset: int) -> None:
        if self.state_path is None:
            return
        try:
            atomic_write_json(self.state_path, {"offset": int(offset)})
        except Exception as exc:
            print(f"telegram state save failed: {type(exc).__name__}", file=sys.stderr)

    def initialize_offset(self) -> int:
        offset = self._load_offset()
        if offset is not None:
            return offset
        if not self.drop_pending:
            return 0
        try:
            updates = self.api.call("getUpdates", {"timeout": 0}, timeout=15)
        except Exception as exc:
            print(f"telegram init failed: {type(exc).__name__}", file=sys.stderr)
            return 0
        last = 0
        if isinstance(updates, list):
            for update in updates:
                if isinstance(update, dict):
                    try:
                        last = max(last, int(update.get("update_id", 0)))
                    except (TypeError, ValueError):
                        pass
        offset = last + 1 if last else 0
        self._save_offset(offset)
        return offset

    def _transcribe_voice(self, media: dict) -> str:
        file_id = media.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            raise TelegramError("voice file_id missing")
        duration = media.get("duration")
        if isinstance(duration, int) and duration > 60:
            raise RuntimeError("voice too long")
        info = self.api.call("getFile", {"file_id": file_id})
        if not isinstance(info, dict):
            raise TelegramError("getFile invalid")
        file_path = str(info.get("file_path") or "")
        if not file_path or ".." in file_path.split("/"):
            raise TelegramError("getFile path invalid")
        import voice_stt

        if self._stt is None:
            self._stt = voice_stt.load_client(self.env)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "voice.oga"
            self.api.download_file(file_path, dest)
            return voice_stt.transcribe_file(dest, self.env, client=self._stt)

    def handle_message(self, message: dict, now=None):
        if not isinstance(message, dict):
            return None
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        if str(chat.get("id", "")) != self.chat_id:
            return None

        loc = message.get("location")
        if isinstance(loc, dict) and not message.get("text"):
            import briefing

            try:
                data = briefing.save_location(float(loc["latitude"]), float(loc["longitude"]),
                                              "lokasi Telegram", self.calendar_path)
                reply = f"OK lokasi cuaca disimpan ({data['lat']}, {data['lon']})."
            except Exception as exc:
                print(f"telegram location failed: {type(exc).__name__}", file=sys.stderr)
                reply = "Lokasi gagal disimpan."
            self._safe_send(reply)
            return reply

        prefix = ""
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            media = message.get("voice") or message.get("audio")
            if not isinstance(media, dict):
                return None
            try:
                transcript = self._transcribe_voice(media)
            except RuntimeError as exc:
                reason = str(exc)
                print(f"telegram voice failed: {reason}", file=sys.stderr)
                reply = {
                    "stt unavailable": "Voice note belum siap: GROQ_API_KEY belum diisi.",
                    "stt rate limited": "Voice note ditolak: kuota STT habis, coba lagi nanti.",
                    "stt auth failed": "Voice note gagal: GROQ_API_KEY tidak valid.",
                    "voice too long": "Voice note maksimal 60 detik.",
                }.get(reason, "Voice note gagal diproses.")
                self._safe_send(reply)
                return reply
            except Exception as exc:
                print(f"telegram voice failed: {type(exc).__name__}", file=sys.stderr)
                reply = "Voice note gagal diproses."
                self._safe_send(reply)
                return reply
            if not transcript:
                reply = "Suara tidak terdengar jelas."
                self._safe_send(reply)
                return reply
            text = transcript
            prefix = f'Dengar: "{transcript}"\n'

        try:
            if time.monotonic() - self._last_msg > 600:
                self.history.clear()  # quiet for 10 min: new conversation
            self._last_msg = time.monotonic()
            reply = command_handler.handle_text(
                text, now=now, env=self.env, calendar_path=self.calendar_path,
                history=self.history,
            )
            self.history += [("user", text[:300]), ("assistant", str(reply)[:300])]
            del self.history[:-8]
        except Exception as exc:
            print(f"telegram command failed: {type(exc).__name__}", file=sys.stderr)
            reply = "Maaf: gagal memproses perintah."
        full = prefix + reply
        self._safe_send(full, getattr(reply, "buttons", None), getattr(reply, "parse_mode", None))
        return full

    def _safe_send(self, text: str, markup: dict | None = None,
                   parse_mode: str | None = None) -> None:
        if markup is None:
            markup = getattr(text, "buttons", None)
        if parse_mode is None:
            parse_mode = getattr(text, "parse_mode", None)
        chunks = _split_message(str(text), parse_mode)
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            try:
                if parse_mode:
                    self.api.send_message(self.chat_id, chunk,
                                          markup if (markup and last) else None,
                                          parse_mode=parse_mode)
                elif markup and last:
                    self.api.send_message(self.chat_id, chunk, markup)
                else:
                    self.api.send_message(self.chat_id, chunk)
            except Exception as exc:
                print(f"telegram send failed: {type(exc).__name__}", file=sys.stderr)

    def handle_callback(self, query: dict, now=None):
        """Inline button press: allowlisted chat, single-use token, buttons removed."""
        if not isinstance(query, dict):
            return None
        message = query.get("message") if isinstance(query.get("message"), dict) else {}
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        sender = query.get("from") if isinstance(query.get("from"), dict) else {}
        if str(chat.get("id", "")) != self.chat_id or str(sender.get("id", "")) != self.chat_id:
            return None
        import buttons

        entry = buttons.consume(self.env, str(query.get("data") or ""))
        try:
            self.api.call("answerCallbackQuery", {
                "callback_query_id": str(query.get("id", "")),
                "text": entry["label"] if entry else "Tombol sudah kedaluwarsa atau dipakai.",
            })
        except Exception as exc:
            print(f"telegram answer failed: {type(exc).__name__}", file=sys.stderr)
        try:  # disable the keyboard so it cannot be pressed twice
            self.api.call("editMessageReplyMarkup", {
                "chat_id": self.chat_id, "message_id": str(message.get("message_id", "")),
                "reply_markup": json.dumps({"inline_keyboard": []}),
            })
        except Exception:
            pass
        if not entry:
            return None
        try:
            reply = command_handler.handle_button(entry, self.env, self.calendar_path, now)
        except Exception as exc:
            print(f"telegram button failed: {type(exc).__name__}", file=sys.stderr)
            reply = "Maaf: gagal memproses tombol."
        self._safe_send(reply)
        return reply

    def poll_forever(self) -> None:
        offset = self.initialize_offset()
        print("telegram bot: polling")
        while True:
            try:
                updates = self.api.call(
                    "getUpdates",
                    {
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": '["message","callback_query"]',
                    },
                    timeout=35,
                )
                if not isinstance(updates, list):
                    updates = []
                for update in updates:
                    if not isinstance(update, dict):
                        continue
                    try:
                        update_id = int(update.get("update_id"))
                    except (TypeError, ValueError):
                        continue
                    if update_id < offset:
                        continue
                    if isinstance(update.get("callback_query"), dict):
                        try:
                            self.handle_callback(update["callback_query"])
                        except Exception as exc:
                            print(f"telegram callback failed: {type(exc).__name__}", file=sys.stderr)
                    message = update.get("message")
                    if isinstance(message, dict):
                        try:
                            self.handle_message(message)
                        except Exception as exc:
                            print(
                                f"telegram handle failed: {type(exc).__name__}",
                                file=sys.stderr,
                            )
                    offset = update_id + 1
                    self._save_offset(offset)
            except KeyboardInterrupt:
                return
            except Exception as exc:
                print(f"telegram poll failed: {type(exc).__name__}", file=sys.stderr)
                time.sleep(3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Telegram assistant bot")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--calendar", default=None)
    args = parser.parse_args(argv)
    load_env(Path(args.env_file))
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("telegram config missing", file=sys.stderr)
        return 2
    state_dir = Path(
        args.state_dir
        or os.environ.get("NOTIFY_STATE_DIR")
        or "/run/edge-assistant"
    )
    bot = TelegramBot(
        TelegramAPI(token),
        os.environ,
        chat_id,
        calendar_path=args.calendar,
        state_path=state_dir / "telegram.json",
    )
    bot.poll_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
