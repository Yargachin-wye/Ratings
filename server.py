#!/usr/bin/env python3
"""Локальный сервер для списка оценённых игр.

Раздаёт index.html, читает игры из library.md и хранит картинки в images/.
Запуск: start.cmd (или `python server.py`).
"""

import json
import mimetypes
import os
import re
import socket
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")

ROOT = os.path.dirname(os.path.abspath(__file__))
IMAGES_DIR = os.path.join(ROOT, "images")
INDEX_PATH = os.path.join(IMAGES_DIR, "index.json")
LIBRARY_PATH = os.path.join(ROOT, "library.md")

MAX_BYTES = 25 * 1024 * 1024
MAX_REVIEW = 500
ALLOWED = {
    "image/webp": ".webp",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
}
ROW = re.compile(
    r"^\|\s*(?P<title>[^|]+?)\s*\|\s*(?P<rating>\d{1,2})\s*\|\s*(?P<review>.*?)\s*\|\s*$"
)
ROW_SHORT = re.compile(r"^\|\s*(?P<title>[^|]+?)\s*\|\s*(?P<rating>\d{1,2})\s*\|\s*$")
_index_lock = threading.Lock()
_library_lock = threading.Lock()


def parse_row(line):
    text = line.strip()
    match = ROW.match(text)
    if match:
        review = match.group("review").replace("\\|", "|")
        return match.group("title"), int(match.group("rating")), review
    match = ROW_SHORT.match(text)
    if match:
        return match.group("title"), int(match.group("rating")), ""
    return None


def format_row(title, rating, review):
    safe = " ".join(review.split()).replace("|", "\\|")
    return f"| {title} | {rating} | {safe} |"


def load_games():
    games = []
    try:
        with open(LIBRARY_PATH, encoding="utf-8", newline="") as f:
            for raw in f:
                parsed = parse_row(raw)
                if parsed:
                    games.append({
                        "title": parsed[0],
                        "rating": parsed[1],
                        "review": parsed[2],
                    })
    except FileNotFoundError:
        pass
    return games


def update_game(title, rating=None, review=None):
    with _library_lock:
        with open(LIBRARY_PATH, encoding="utf-8", newline="") as f:
            lines = f.read().splitlines(keepends=True)

        found = False
        new_rating = rating
        new_review = review
        for i, line in enumerate(lines):
            parsed = parse_row(line)
            if not parsed or parsed[0] != title:
                continue
            found = True
            new_rating = parsed[1] if rating is None else rating
            new_review = parsed[2] if review is None else review
            body = line.rstrip("\r\n")
            lines[i] = format_row(title, new_rating, new_review) + line[len(body):]
            break

        if not found:
            return None

        tmp = LIBRARY_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write("".join(lines))
        os.replace(tmp, LIBRARY_PATH)
        return {"title": title, "rating": new_rating, "review": new_review}


def append_game(title, rating, review):
    with _library_lock:
        with open(LIBRARY_PATH, encoding="utf-8", newline="") as f:
            text = f.read()

        key = title.casefold()
        for line in text.splitlines():
            parsed = parse_row(line)
            if parsed and parsed[0].casefold() == key:
                return None

        eol = "\r\n" if "\r\n" in text else "\n"
        if text and not text.endswith(("\n", "\r")):
            text += eol
        text += format_row(title, rating, review) + eol

        tmp = LIBRARY_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, LIBRARY_PATH)
        return {"title": title, "rating": rating, "review": review}


def load_index():
    try:
        with open(INDEX_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("games"), dict):
            return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {"games": {}}


def public_index():
    index = load_index()
    games = {}
    for title, entry in index["games"].items():
        name = os.path.basename(entry.get("file", ""))
        if not name:
            continue
        updated = str(entry.get("updated", ""))
        games[title] = {
            "file": name,
            "updated": updated,
            "url": f"/images/{name}?v={updated}",
        }
    return {"games": games}


def save_index(index):
    os.makedirs(IMAGES_DIR, exist_ok=True)
    tmp = INDEX_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, INDEX_PATH)


def slugify(title):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "game"


def unique_slug(title, index):
    used = {
        os.path.splitext(entry.get("file", ""))[0]
        for other, entry in index["games"].items()
        if other != title
    }
    base = slugify(title)
    slug, n = base, 2
    while slug in used:
        slug = f"{base}-{n}"
        n += 1
    return slug


def image_path(entry):
    name = os.path.basename(entry.get("file", ""))
    return os.path.join(IMAGES_DIR, name) if name else None


class Handler(SimpleHTTPRequestHandler):
    server_version = "Ratings/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, cache="no-store"):
        if not os.path.isfile(path):
            return self._json(404, {"error": "not found"})
        with open(path, "rb") as f:
            body = f.read()
        ctype = self.guess_type(path) or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/games":
            return self._json(200, load_games())
        if path == "/api/images":
            return self._json(200, public_index())
        if path in ("/", "/index.html"):
            return self._send_file(os.path.join(ROOT, "index.html"))
        if path.startswith("/images/"):
            name = os.path.basename(path)
            if not name or name == "index.json" or name.startswith("."):
                return self._json(404, {"error": "not found"})
            return self._send_file(os.path.join(IMAGES_DIR, name), "public, max-age=31536000")
        return self._json(404, {"error": "not found"})

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json(400, {"error": "bad content-length"})
            return None
        if length <= 0 or length > 64 * 1024:
            self._json(400, {"error": "bad body"})
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "invalid json"})
            return None
        if not isinstance(payload, dict):
            self._json(400, {"error": "invalid json"})
            return None
        return payload

    def _create_game(self):
        payload = self._read_json()
        if payload is None:
            return

        raw_title = payload.get("title")
        if not isinstance(raw_title, str):
            return self._json(400, {"error": "title required"})
        title = " ".join(raw_title.split())
        if not title or "|" in title or len(title) > 120:
            return self._json(400, {"error": "invalid title"})

        rating = payload.get("rating", 0)
        if isinstance(rating, bool) or not isinstance(rating, int) or not 0 <= rating <= 10:
            return self._json(400, {"error": "rating must be 0..10"})

        review = payload.get("review", "")
        if not isinstance(review, str):
            return self._json(400, {"error": "review must be a string"})
        review = " ".join(review.split())[:MAX_REVIEW]

        created = append_game(title, rating, review)
        if created is None:
            return self._json(409, {"error": "game already exists"})
        return self._json(201, created)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/api/games":
            return self._create_game()
        if url.path != "/api/images":
            return self._json(404, {"error": "not found"})

        title = (parse_qs(url.query).get("title") or [""])[0].strip()
        if not title:
            return self._json(400, {"error": "title required"})

        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = ALLOWED.get(ctype)
        if not ext:
            return self._json(415, {"error": "unsupported image type: " + (ctype or "unknown")})

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad content-length"})
        if length <= 0:
            return self._json(400, {"error": "empty body"})
        if length > MAX_BYTES:
            return self._json(413, {"error": "image too large"})

        data = self.rfile.read(length)
        if len(data) != length:
            return self._json(400, {"error": "incomplete body"})

        with _index_lock:
            index = load_index()
            entry = index["games"].get(title)
            if entry:
                stem = os.path.splitext(os.path.basename(entry.get("file", "")))[0]
            else:
                stem = ""
            if not stem:
                stem = unique_slug(title, index)
            filename = stem + ext
            os.makedirs(IMAGES_DIR, exist_ok=True)
            if entry and entry.get("file") != filename:
                old = image_path(entry)
                if old:
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            with open(os.path.join(IMAGES_DIR, filename), "wb") as f:
                f.write(data)
            updated = str(int(time.time() * 1000))
            index["games"][title] = {"file": filename, "updated": updated}
            save_index(index)

        self._json(200, {
            "title": title,
            "file": filename,
            "updated": updated,
            "url": f"/images/{filename}?v={updated}",
        })

    def do_PATCH(self):
        url = urlparse(self.path)
        if url.path != "/api/games":
            return self._json(404, {"error": "not found"})

        title = (parse_qs(url.query).get("title") or [""])[0].strip()
        if not title:
            return self._json(400, {"error": "title required"})

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad content-length"})
        if length <= 0 or length > 64 * 1024:
            return self._json(400, {"error": "bad body"})

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._json(400, {"error": "invalid json"})
        if not isinstance(payload, dict):
            return self._json(400, {"error": "invalid json"})

        rating = payload.get("rating")
        review = payload.get("review")
        if rating is None and review is None:
            return self._json(400, {"error": "nothing to update"})

        if rating is not None:
            if isinstance(rating, bool) or not isinstance(rating, int) or not 0 <= rating <= 10:
                return self._json(400, {"error": "rating must be 0..10"})

        if review is not None:
            if not isinstance(review, str):
                return self._json(400, {"error": "review must be a string"})
            review = " ".join(review.split())[:MAX_REVIEW]

        updated = update_game(title, rating, review)
        if updated is None:
            return self._json(404, {"error": "unknown game"})
        return self._json(200, updated)

    def do_DELETE(self):
        url = urlparse(self.path)
        if url.path != "/api/images":
            return self._json(404, {"error": "not found"})

        title = (parse_qs(url.query).get("title") or [""])[0].strip()
        if not title:
            return self._json(400, {"error": "title required"})

        with _index_lock:
            index = load_index()
            entry = index["games"].pop(title, None)
            if entry:
                path = image_path(entry)
                if path:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                save_index(index)

        self._json(200, {"title": title, "removed": bool(entry)})


def port_is_free(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def main():
    port = int(os.environ.get("RATINGS_PORT", "8765"))
    httpd = None
    for candidate in range(port, port + 20):
        if not port_is_free(candidate):
            continue
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit("Не удалось найти свободный порт")

    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Ratings: {url}", flush=True)
    print("Ctrl+C — остановить сервер", flush=True)
    if os.environ.get("RATINGS_NO_BROWSER") == "1":
        print(f"Откройте {url} в браузере", flush=True)
    else:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
