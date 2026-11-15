#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
会议室预订系统 —— 单文件服务器（仅使用 Python 标准库，无第三方依赖）。

[启动]
    python3 app.py                    # 默认端口 8000
    python3 app.py --port 8080        # 换端口
    python3 app.py --host 0.0.0.0 --port 8000

[打开网页]
    本机:      http://localhost:8000/
    团队成员:  http://<服务器IP>:8000/       例如 http://192.168.1.10:8000/
    管理看板:  http://<服务器IP>:8000/dashboard.html

[为什么能解决“双订”和“取消后记录不更新”]
    所有预订都写入与本文件同目录的 SQLite 文件 bookings.db，
    并且只有【一个】服务器进程在读它。所有人访问【同一个地址】，
    看到的就是同一份数据。请勿每台电脑各开一份服务、各用一个数据库文件。

[接口一览 - 前端页面会自动调用]
    GET  /api/rooms                          列出 6 间会议室
    GET  /api/availability?room=1&date=YYYY-MM-DD
    GET  /api/bookings?date=YYYY-MM-DD       列出某天预订（仅未取消）
    GET  /api/analytics?from=YYYY-MM-DD&to=YYYY-MM-DD   管理员统计（含首尾日）
    POST /api/bookings                       {room_id, date, start, end, booker}
    POST /api/cancel                         {id}
    POST /api/bookings/<id>/cancel

[规则]
    可预订 08:00-20:00，时间按 30 分钟对齐，不跨天，开始时间必须早于结束时间。
    同一会议室、同一天，只有 [start, end) 半开区间重叠才算冲突（边界相接不算冲突），
    冲突返回 HTTP 409。
    取消不再物理删除记录，而是标记 status='cancelled' 并写入 cancelled_at；
    可用性查询与冲突校验只认未取消记录，因此取消后时段仍立即可以被重新预订。
    注意：取消统计自本次升级起累积，升级前已被删除的取消无法追溯，不得伪造成 0。
"""

import argparse
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("BOOKING_DB") or os.path.join(BASE_DIR, "bookings.db")
INDEX_PATH = os.path.join(BASE_DIR, "index.html")
DASHBOARD_PATH = os.path.join(BASE_DIR, "dashboard.html")

DAY_START_MIN = 8 * 60
DAY_END_MIN = 20 * 60
SLOT_MINUTES = 30
SLOT_COUNT = (DAY_END_MIN - DAY_START_MIN) // SLOT_MINUTES

ROOMS = [{"id": i, "name": "会议室 %d 号" % i} for i in range(1, 7)]
ROOM_IDS = set(r["id"] for r in ROOMS)

WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")

_db_lock = threading.Lock()

ACTIVE_SQL = "(status IS NULL OR status = 'active')"


def room_name(room_id):
    for r in ROOMS:
        if r["id"] == room_id:
            return r["name"]
    return "会议室 %s" % room_id


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """创建/迁移数据库。旧库用 ALTER TABLE 补列，保留原有预订数据不丢。"""
    conn = get_conn()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS bookings ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " room_id INTEGER NOT NULL,"
            " date TEXT NOT NULL,"
            " start_min INTEGER NOT NULL,"
            " end_min INTEGER NOT NULL,"
            " booker TEXT NOT NULL,"
            " created_at TEXT NOT NULL,"
            " status TEXT NOT NULL DEFAULT 'active',"
            " cancelled_at TEXT)"
        )
        # 兼容旧库：缺列则补列（已有数据行 status 会得到默认值 'active'）
        cols = set(r["name"] for r in conn.execute("PRAGMA table_info(bookings)").fetchall())
        if "status" not in cols:
            conn.execute("ALTER TABLE bookings ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        if "cancelled_at" not in cols:
            conn.execute("ALTER TABLE bookings ADD COLUMN cancelled_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_room_date ON bookings(room_id, date)")
        conn.commit()
    finally:
        conn.close()


def to_min(text):
    m = TIME_RE.match(text or "")
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def to_hm(minutes):
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def valid_date(text):
    if not DATE_RE.match(text or ""):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def validate(date_str, start_str, end_str):
    """返回 (start_min, end_min, None) 或 (None, None, 错误信息)。"""
    if not valid_date(date_str):
        return None, None, "日期格式不正确，应为 YYYY-MM-DD（例如 2026-11-15）。"
    s = to_min(start_str)
    e = to_min(end_str)
    if s is None or e is None:
        return None, None, "时间格式不正确，应为 HH:MM（例如 09:00）。"
    if s % SLOT_MINUTES != 0 or e % SLOT_MINUTES != 0:
        return None, None, "时间必须按 30 分钟对齐（例如 09:00、09:30）。"
    if s < DAY_START_MIN or e > DAY_END_MIN:
        return None, None, "可预订时间为 08:00-20:00。"
    if s >= e:
        return None, None, "开始时间必须早于结束时间。"
    return s, e, None


def row_to_dict(row):
    keys = row.keys()
    status = row["status"] if "status" in keys and row["status"] else "active"
    cancelled_at = row["cancelled_at"] if "cancelled_at" in keys else None
    return {
        "id": row["id"],
        "room_id": row["room_id"],
        "room_name": room_name(row["room_id"]),
        "date": row["date"],
        "start": to_hm(row["start_min"]),
        "end": to_hm(row["end_min"]),
        "start_min": row["start_min"],
        "end_min": row["end_min"],
        "booker": row["booker"],
        "created_at": row["created_at"],
        "status": status,
        "cancelled_at": cancelled_at,
    }


def list_bookings(date_str=None, room_raw=None):
    sql = "SELECT * FROM bookings"
    params = []
    where = [ACTIVE_SQL]
    if date_str:
        where.append("date = ?")
        params.append(date_str)
    if room_raw:
        try:
            where.append("room_id = ?")
            params.append(int(room_raw))
        except (TypeError, ValueError):
            pass
    sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY room_id, start_min"
    conn = get_conn()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [row_to_dict(r) for r in rows]


def availability(room_id, date_str):
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE room_id = ? AND date = ?"
            " AND " + ACTIVE_SQL + " ORDER BY start_min",
            (room_id, date_str),
        ).fetchall()
    finally:
        conn.close()
    bookings = [row_to_dict(r) for r in rows]
    slots = []
    for s in range(DAY_START_MIN, DAY_END_MIN, SLOT_MINUTES):
        e = s + SLOT_MINUTES
        hit = None
        for b in bookings:
            if b["start_min"] < e and b["end_min"] > s:
                hit = b
                break
        slots.append({
            "start": to_hm(s),
            "end": to_hm(e),
            "status": "booked" if hit else "free",
            "booking": hit,
        })
    return {
        "room_id": room_id,
        "room_name": room_name(room_id),
        "date": date_str,
        "window": {"start": "08:00", "end": "20:00", "slot_minutes": SLOT_MINUTES},
        "slots": slots,
        "bookings": bookings,
    }


def create_booking(room_raw, date_str, start_str, end_str, booker):
    try:
        room_id = int(room_raw)
    except (TypeError, ValueError):
        return None, "会议室编号不正确，请传 room_id=1..6。", 400
    if room_id not in ROOM_IDS:
        return None, "会议室不存在，请选择 1-6 号会议室。", 400
    booker = (booker or "").strip()
    if not booker:
        return None, "请填写预订人姓名。", 400
    s, e, err = validate(date_str, start_str, end_str)
    if err:
        return None, err, 400
    with _db_lock:
        conn = get_conn()
        try:
            conflict = conn.execute(
                "SELECT * FROM bookings WHERE room_id = ? AND date = ?"
                " AND " + ACTIVE_SQL + ""
                " AND start_min < ? AND end_min > ?"
                " ORDER BY start_min LIMIT 1",
                (room_id, date_str, e, s),
            ).fetchone()
            if conflict is not None:
                msg = "预订冲突：%s 在 %s 已被 %s 预订（%s-%s），请另选时段。" % (
                    room_name(room_id), date_str, conflict["booker"],
                    to_hm(conflict["start_min"]), to_hm(conflict["end_min"]))
                return None, msg, 409
            cur = conn.execute(
                "INSERT INTO bookings (room_id, date, start_min, end_min, booker, created_at, status)"
                " VALUES (?, ?, ?, ?, ?, ?, 'active')",
                (room_id, date_str, s, e, booker,
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,)).fetchone()
        finally:
            conn.close()
    return row_to_dict(row), None, 201


def cancel_booking(booking_id):
    """保留记录并标记为已取消（不再物理删除），时段立即释放。"""
    try:
        booking_id = int(booking_id)
    except (TypeError, ValueError):
        return None, "预订编号不正确。", 400
    with _db_lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM bookings WHERE id = ? AND " + ACTIVE_SQL,
                (booking_id,),
            ).fetchone()
            if row is None:
                return None, "找不到该预订（可能已被取消）。", 404
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "UPDATE bookings SET status = 'cancelled', cancelled_at = ? WHERE id = ?",
                (now, booking_id),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        finally:
            conn.close()
    return row_to_dict(row), None, 200


def analytics(from_str, to_str):
    """只读统计。区间含首尾日；空区间/无数据房间返回 0，不报错。"""
    today = datetime.now().date()
    if not valid_date(from_str or ""):
        from_str = (today - timedelta(days=29)).strftime("%Y-%m-%d")
    if not valid_date(to_str or ""):
        to_str = today.strftime("%Y-%m-%d")

    days = (datetime.strptime(to_str, "%Y-%m-%d").date()
            - datetime.strptime(from_str, "%Y-%m-%d").date()).days + 1
    if days < 1:
        days = 1

    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE date >= ? AND date <= ?",
            (from_str, to_str),
        ).fetchall()
    finally:
        conn.close()

    room_stats = {}
    for r in ROOMS:
        room_stats[r["id"]] = {
            "room_id": r["id"], "room_name": r["name"],
            "bookings": 0, "total_minutes": 0, "cancelled": 0,
        }
    weekday_counts = [0] * 7
    slot_counts = [0] * SLOT_COUNT
    date_active = {}

    for row in rows:
        rid = row["room_id"]
        if rid not in room_stats:
            continue
        st = (row["status"] or "active")
        if st == "cancelled":
            room_stats[rid]["cancelled"] += 1
            continue
        room_stats[rid]["bookings"] += 1
        room_stats[rid]["total_minutes"] += max(0, row["end_min"] - row["start_min"])
        d = row["date"]
        try:
            wd = datetime.strptime(d, "%Y-%m-%d").weekday()
        except ValueError:
            wd = 0
        weekday_counts[wd] += 1
        date_active[d] = date_active.get(d, 0) + 1
        for s in range(row["start_min"], row["end_min"], SLOT_MINUTES):
            idx = (s - DAY_START_MIN) // SLOT_MINUTES
            if 0 <= idx < SLOT_COUNT:
                slot_counts[idx] += 1

    def rate(cancelled, bookings):
        denom = cancelled + bookings
        if denom <= 0:
            return None
        return round(cancelled / float(denom) * 100.0, 1)

    rooms_out = []
    for r in ROOMS:
        st = room_stats[r["id"]]
        st["total_hours"] = round(st["total_minutes"] / 60.0, 2)
        st["cancel_rate"] = rate(st["cancelled"], st["bookings"])
        cap_min = days * (DAY_END_MIN - DAY_START_MIN)
        st["usage_rate"] = (round(st["total_minutes"] / float(cap_min) * 100.0, 1)
                            if cap_min > 0 else None)
        rooms_out.append(st)

    total_bookings = sum(s["bookings"] for s in rooms_out)
    total_minutes = sum(s["total_minutes"] for s in rooms_out)
    total_cancelled = sum(s["cancelled"] for s in rooms_out)

    busiest_date = None
    if date_active:
        bd = sorted(date_active.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        busiest_date = {"date": bd[0], "bookings": bd[1]}

    busiest_slot = None
    if any(slot_counts):
        bi = max(range(SLOT_COUNT), key=lambda i: slot_counts[i])
        s0 = DAY_START_MIN + bi * SLOT_MINUTES
        busiest_slot = {"start": to_hm(s0), "end": to_hm(s0 + SLOT_MINUTES),
                        "count": slot_counts[bi]}

    return {
        "from": from_str,
        "to": to_str,
        "window": {"start": "08:00", "end": "20:00", "slot_minutes": SLOT_MINUTES},
        "rooms": rooms_out,
        "totals": {
            "bookings": total_bookings,
            "total_minutes": total_minutes,
            "total_hours": round(total_minutes / 60.0, 2),
            "cancelled": total_cancelled,
            "cancel_rate": rate(total_cancelled, total_bookings),
            "usage_rate": (round(total_minutes / float(days * len(ROOMS) * (DAY_END_MIN - DAY_START_MIN)) * 100.0, 1)
                           if days * len(ROOMS) * (DAY_END_MIN - DAY_START_MIN) > 0 else None),
        },
        "weekday": [
            {"weekday": i, "name": WEEKDAY_NAMES[i], "bookings": weekday_counts[i]}
            for i in range(7)
        ],
        "slots": [
            {"start": to_hm(DAY_START_MIN + i * SLOT_MINUTES),
             "end": to_hm(DAY_START_MIN + (i + 1) * SLOT_MINUTES),
             "count": slot_counts[i]}
            for i in range(SLOT_COUNT)
        ],
        "busiest_date": busiest_date,
        "busiest_slot": busiest_slot,
        "cancel_note": "取消统计自本次升级起累积（升级前已被删除的取消无法追溯）。",
        "cancel_rate_note": "取消率 = 已取消数 ÷（有效预订数＋已取消数），分母为 0 时显示“无数据”。",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "MeetingRoomBooking/1.1"

    def log_message(self, fmt, *args):
        print("[server] %s" % (fmt % args))

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, ctype):
        with open(path, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            if os.path.exists(INDEX_PATH):
                self._send_file(INDEX_PATH, "text/html; charset=utf-8")
            else:
                self._send_json({"error": "找不到 index.html，请与 app.py 放在同一目录。"}, 500)
            return

        if path in ("/dashboard.html", "/dashboard"):
            if os.path.exists(DASHBOARD_PATH):
                self._send_file(DASHBOARD_PATH, "text/html; charset=utf-8")
            else:
                self._send_json({"error": "找不到 dashboard.html，请与 app.py 放在同一目录。"}, 500)
            return

        if path == "/api/rooms":
            self._send_json({
                "rooms": ROOMS,
                "window": {"start": "08:00", "end": "20:00", "slot_minutes": SLOT_MINUTES},
            })
            return

        if path == "/api/availability":
            room_raw = (qs.get("room") or [""])[0]
            date_str = (qs.get("date") or [""])[0]
            try:
                room_id = int(room_raw)
            except (TypeError, ValueError):
                self._send_json({"error": "会议室编号不正确，请传 room=1..6。"}, 400)
                return
            if room_id not in ROOM_IDS:
                self._send_json({"error": "会议室不存在，请选择 1-6 号会议室。"}, 400)
                return
            if not valid_date(date_str):
                self._send_json({"error": "日期格式不正确，应为 YYYY-MM-DD。"}, 400)
                return
            self._send_json(availability(room_id, date_str))
            return

        if path == "/api/bookings":
            date_str = (qs.get("date") or [""])[0]
            room_raw = (qs.get("room") or [""])[0]
            self._send_json({"bookings": list_bookings(date_str or None, room_raw or None)})
            return

        if path == "/api/analytics":
            from_str = (qs.get("from") or [""])[0]
            to_str = (qs.get("to") or [""])[0]
            if from_str and not valid_date(from_str):
                self._send_json({"error": "from 日期格式不正确，应为 YYYY-MM-DD。"}, 400)
                return
            if to_str and not valid_date(to_str):
                self._send_json({"error": "to 日期格式不正确，应为 YYYY-MM-DD。"}, 400)
                return
            self._send_json(analytics(from_str, to_str))
            return

        self._send_json({"error": "未找到该接口：%s" % path}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        data = self._read_json()
        if data is None:
            self._send_json({"error": "请求体不是合法的 JSON。"}, 400)
            return

        if path == "/api/bookings":
            booking, err, status = create_booking(
                data.get("room_id", data.get("room")),
                data.get("date"),
                data.get("start"),
                data.get("end"),
                data.get("booker"),
            )
            if err:
                self._send_json({"error": err}, status)
            else:
                self._send_json({"message": "预订成功。", "booking": booking}, status)
            return

        if path == "/api/cancel":
            booking, err, status = cancel_booking(data.get("id", data.get("booking_id")))
            if err:
                self._send_json({"error": err}, status)
            else:
                self._send_json({"message": "已取消，时段已释放，可立即再次预订。",
                                 "booking": booking}, status)
            return

        m = re.match(r"^/api/bookings/([0-9]+)/cancel$", path)
        if m:
            booking, err, status = cancel_booking(m.group(1))
            if err:
                self._send_json({"error": err}, status)
            else:
                self._send_json({"message": "已取消，时段已释放，可立即再次预订。",
                                 "booking": booking}, status)
            return

        self._send_json({"error": "未找到该接口：%s" % path}, 404)


def main():
    parser = argparse.ArgumentParser(description="会议室预订系统（单文件服务器）")
    parser.add_argument("--host", default="0.0.0.0",
                        help="监听地址，默认 0.0.0.0（局域网其他电脑可访问）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    args = parser.parse_args()

    init_db()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    port = server.server_address[1]
    print("============================================================")
    print("  会议室预订系统已启动")
    print("  本机访问:   http://localhost:%d/" % port)
    print("  管理看板:   http://localhost:%d/dashboard.html" % port)
    print("  同事访问:   http://<这台机器的IP>:%d/" % port)
    print("  共享数据:   %s" % DB_PATH)
    print("  提示: 所有人必须访问【同一个地址】才能共享同一份预订数据。")
    print("  停止服务:   按 Ctrl+C")
    print("============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        print("正在停止服务...")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
