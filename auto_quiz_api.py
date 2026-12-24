# language: Python, file: auto_quiz_api.py, target: Windows 11, Python 3.14+
import argparse
import html
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

AUTH_URL = "https://tnvn-pro.vivas.vn/id/login"
AUTH_V = (
    "Bearer eyJhbGciOiJIUzUxMiJ9."
    "eyJzdWIiOiJ2aXZhc190bnZuIiwiSXNzdWVyIjoiSXNzdWVyIiwiZXhwIjoyNTUyMDMwMTYxLCJpYXQiOjE2OTk5NTMzNjF9."
    "hB7C-uFT43ZBRrrwCkjSUfQoNfHJlmEbENmYAIJtkCbHZncTxDJh99QO6Hzu9Mk2C9zSExxQSmR4vNBXPYx2ow"
)
BASE_HOST = "competition-app.vivas.vn"
BASE_PREFIX = "/v2"
DEFAULT_COMP_ID = 370
OPTIMAL_SOLVE_TIMES = {370: 6.2, 330: 9.1, 299: 15.2, 348: 15.2}

SCRIPT_DIR = Path(__file__).resolve().parent
ANSWERS_FILE = SCRIPT_DIR / "answers.json"
UNKNOWN_FILE = SCRIPT_DIR / "unknown_questions.json"
PROGRESS_FILE = SCRIPT_DIR / "progress_api_log.json"
TOKEN_FILE = SCRIPT_DIR / "token.txt"


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def login_vivas(username: str, password: str) -> tuple[str, str]:
    headers = {
        "Content-Type": "application/json; charset=UTF-8",
        "AppId": "2",
        "Tenant-Id": "2",
        "AuthorizationV": AUTH_V,
        "User-Agent": "Dart/3.0",
    }
    payload = {"user_name": username.strip(), "password": password, "platform": 1}
    req = urllib.request.Request(
        AUTH_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", "ignore")
        raise RuntimeError(f"Dang nhap that bai (HTTP {e.code}): {err_body}")

    if data.get("code") != 0:
        raise RuntimeError(f"Dang nhap that bai (code={data.get('code')}): {data.get('message')}")

    d = data.get("data") or {}
    token = d.get("auth_token")
    if not token:
        raise RuntimeError("Khong nhan duoc auth_token tu server.")
    profile = ((d.get("account") or {}).get("profile") or {})
    full_name = profile.get("full_name") or profile.get("nick_name") or username
    TOKEN_FILE.write_text(token, encoding="utf-8")
    return token, full_name


def load_answer_bank() -> dict[str, list[str]]:
    if not ANSWERS_FILE.is_file():
        return {}
    raw = json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))
    bank: dict[str, list[str]] = {}
    for k, v in raw.items():
        if k.startswith("_"):
            continue
        nk = normalize_text(k)
        if not nk:
            continue
        vals = v if isinstance(v, list) else [v]
        bank[nk] = [normalize_text(str(x)) for x in vals if str(x).strip()]
    return bank


def save_unknown_questions(unknowns: dict[str, list[str]]) -> None:
    if not unknowns:
        return
    existing: dict[str, list[str]] = {}
    if UNKNOWN_FILE.is_file():
        try:
            existing = json.loads(UNKNOWN_FILE.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing.update(unknowns)
    UNKNOWN_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


class VivasClient:
    def __init__(self, token: str):
        self.token = token
        self.conn = http.client.HTTPSConnection(BASE_HOST, timeout=15)
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "UnitCode": "TW",
            "AppId": "2",
            "User-Agent": "Mozilla/5.0",
            "Connection": "keep-alive",
        }

    def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        for attempt in range(2):
            try:
                self.conn.request(method, f"{BASE_PREFIX}{path}", body=body, headers=self.headers)
                resp = self.conn.getresponse()
                raw = resp.read().decode("utf-8", "ignore")
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status} {path}: {raw[:300]}")
                return json.loads(raw)
            except (http.client.HTTPException, OSError):
                self.conn.close()
                self.conn = http.client.HTTPSConnection(BASE_HOST, timeout=15)
                if attempt == 1:
                    raise
        raise RuntimeError("Request failed")


def pick_answers(questions: list[dict], bank: dict[str, list[str]]) -> tuple[list[dict], dict[str, list[str]], int]:
    submitted = []
    unknowns: dict[str, list[str]] = {}
    matched = 0

    for q in questions:
        q_raw = q.get("question_content", "")
        q_norm = normalize_text(q_raw)
        options = q.get("answer") or []
        wanted = bank.get(q_norm)

        picked_ids = []
        if wanted:
            for opt in options:
                if normalize_text(opt.get("name", "")) in wanted:
                    picked_ids.append(opt["id"])
        if picked_ids:
            matched += 1
        else:
            if q_raw:
                unknowns[q_raw] = [opt.get("name", "") for opt in options]
            if options:
                picked_ids = [options[0]["id"]]

        submitted.append({"question": q_raw, "answers": picked_ids})

    return submitted, unknowns, matched


def load_progress(reset: bool) -> dict:
    if reset or not PROGRESS_FILE.is_file():
        return {"completed": 0, "runs": []}
    try:
        return json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"completed": 0, "runs": []}


def save_progress(progress: dict) -> None:
    PROGRESS_FILE.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto Thi Nhanh API (Standalone - Khong can may ao)")
    parser.add_argument("--username", "-u", type=str, default=None, help="Tai khoan dang nhap (Email/SDT/CCCD)")
    parser.add_argument("--password", "-p", type=str, default=None, help="Mat khau dang nhap")
    parser.add_argument("--comp-id", type=int, default=DEFAULT_COMP_ID, help="ID cuoc thi (mac dinh: 370)")
    parser.add_argument("--target-count", type=int, default=None, help="Tong so luot muon dat")
    parser.add_argument("--solve-time", type=float, default=None, help="Thoi gian cho truoc khi nop bai (giay, tu dong toi uu theo cuoc thi)")
    parser.add_argument("--delay", type=float, default=0.2, help="Thoi gian nghi giua moi luot (giay)")
    parser.add_argument("--max-retries", type=int, default=5, help="So lan thu lai neu server tra 500/10001")
    parser.add_argument("--reset", action="store_true", help="Chay moi tu 0 luot")
    parser.add_argument("--token", type=str, default=None, help="JWT token thu cong (tuy chon)")
    parser.add_argument("--dry-run", action="store_true", help="Chi kiem tra dang nhap va thong tin cuoc thi")
    args = parser.parse_args()

    if args.token:
        token = args.token.strip()
        print("[1/3] Dang dung token thu cong...")
    else:
        username = args.username or input("Nhap tai khoan (Email/SDT/CCCD): ").strip()
        password = args.password or input("Nhap mat khau: ").strip()
        if not username or not password:
            raise RuntimeError("Thieu tai khoan hoac mat khau.")
        print(f"[1/3] Dang dang nhap {username} qua API...")
        token, full_name = login_vivas(username, password)
        print(f"      Xin chao: {full_name}")

    client = VivasClient(token)

    print(f"[2/3] Dang kiem tra cuoc thi ID {args.comp_id}...")
    info = client.request("GET", f"/competitions/{args.comp_id}")
    comp_name = (info.get("data") or {}).get("name", f"Competition {args.comp_id}")
    print(f"      Cuoc thi: {comp_name}")

    if args.dry_run:
        print("[DRY-RUN] Ket noi API thanh cong!")
        return 0

    if args.target_count is None:
        raw_cnt = input("Nhap so luot 200/200 muon chay (Enter = 20): ").strip()
        args.target_count = int(raw_cnt) if raw_cnt else 20

    if args.solve_time is None:
        args.solve_time = OPTIMAL_SOLVE_TIMES.get(args.comp_id, 9.1)

    bank = load_answer_bank()
    print(f"[3/3] Da nap {len(bank)} cau hoi trong answers.json")

    progress = load_progress(args.reset)
    done = int(progress.get("completed", 0))
    if done >= args.target_count:
        print(f"[XONG] Da dat {done}/{args.target_count} luot.")
        return 0

    print(f"[BAT DAU] Tien do: {done}/{args.target_count} | Solve time: {args.solve_time}s | Delay: {args.delay}s\n")
    consecutive_errors = 0

    while done < args.target_count:
        t0 = time.perf_counter()
        try:
            detail = client.request("GET", f"/competitions/{args.comp_id}/get-detail")
            exam = (detail.get("data") or {}).get("exam") or {}
            exam_id = exam.get("id")
            questions = exam.get("questions") or []
            if not exam_id or not questions:
                raise RuntimeError(f"Khong lay duoc de thi tu get-detail: {detail}")

            submitted, unknowns, matched = pick_answers(questions, bank)
            if unknowns:
                save_unknown_questions(unknowns)

            elapsed_prep = time.perf_counter() - t0
            remain_wait = args.solve_time - elapsed_prep
            if remain_wait > 0:
                time.sleep(remain_wait)

            res = client.request(
                "POST",
                f"/competitions/{args.comp_id}/submit",
                {"exam_id": exam_id, "answers": submitted},
            )
            if res.get("code") != 0 or not isinstance(res.get("data"), dict):
                raise RuntimeError(f"Submit khong hop le (code={res.get('code')}): {res.get('message')}")

            elapsed = time.perf_counter() - t0
            exam_res = res["data"].get("exam") or {}
            score = exam_res.get("score", "?")
            correct = exam_res.get("correct_answers", "?")
            total_q = exam_res.get("total_questions", len(questions))
            comp_time = exam_res.get("completion_time", "?")

            consecutive_errors = 0
            done += 1
            progress["completed"] = done
            progress["runs"].append(
                {
                    "turn": done,
                    "exam_id": exam_id,
                    "score": score,
                    "correct": correct,
                    "total": total_q,
                    "completion_time": comp_time,
                    "matched_bank": matched,
                    "elapsed_s": round(elapsed, 3),
                }
            )
            save_progress(progress)
            print(
                f"[{done}/{args.target_count}] exam_id={exam_id} | Diem: {score} ({correct}/{total_q}) "
                f"| Server time: {comp_time}s | Khop bank: {matched}/{len(questions)} | {elapsed:.2f}s",
                flush=True,
            )

            if done < args.target_count and args.delay > 0:
                time.sleep(args.delay)

        except Exception as err:
            consecutive_errors += 1
            print(f"[THU LAI {consecutive_errors}/{args.max_retries}] {err}", flush=True)
            if consecutive_errors >= args.max_retries:
                print("[DUNG] Qua so lan thu lai lien tiep.")
                return 1
            time.sleep(2.0)

    print(f"\n[HOAN THANH] Da chay xong {done}/{args.target_count} luot.")
    if UNKNOWN_FILE.is_file():
        print(f"[LUU Y] Co cau hoi chua co trong bank, xem tai: {UNKNOWN_FILE}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[DUNG] Da dung theo yeu cau.")
        sys.exit(0)
    except Exception as exc:
        print(f"\n[LOI] {exc}")
        sys.exit(1)
