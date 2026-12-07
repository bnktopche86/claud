"""통화 녹음 자동 받아쓰기 + Claude 분석 (Windows PC용)

1시간마다 작업 스케줄러가 이 파일을 실행합니다.
  1) 입력 폴더(Drive의 '통화녹음')에서 새 녹음 파일을 찾아 Whisper로 받아쓰기
  2) 아직 분석되지 않은 스크립트가 있으면 Claude Code(claude -p)로 분석
설정은 같은 폴더의 config.json 에서 바꿉니다.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".amr", ".3gp", ".ogg", ".aac", ".opus"}
# 갤럭시 통화 녹음 파일명 예: "통화 홍길동_261207_143015.m4a", "통화 녹음 홍길동_261207_143015.m4a",
# "Call recording 01012345678_261207_143015.m4a"
PREFIX_RE = re.compile(r"^(?:통화(?:\s*녹음)?|call\s*recording)\s+", re.IGNORECASE)
SCRIPT_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_")
STAMP_RE = re.compile(r"^(?P<name>.*?)[_\s-]*(?P<d>\d{6})[_\s-](?P<t>\d{6})$")
# Whisper가 무음 구간에서 지어내는 대표적인 문구 (유튜브 자막 학습 흔적)
HALLUCINATIONS = (
    "다음 영상에서 만나요", "시청해 주셔서 감사합니다", "시청해주셔서 감사합니다",
    "구독과 좋아요", "구독 좋아요", "좋아요와 구독", "자막 제공", "자막 by", "MBC 뉴스",
)
SETTLE_SECONDS = 120  # 업로드 중일 수 있는 최근 파일은 다음 회차에 처리

DEFAULT_CONFIG = {
    "input_dir": r"G:\내 드라이브\통화녹음",
    "output_root": r"G:\내 드라이브\통화분석",
    "model": "large-v3-turbo",
    "device": "cpu",
    "compute_type": "int8",
    "language": "ko",
    "run_analysis": True,
    "claude_command": "claude",
    "claude_timeout_minutes": 30,
    # 이 날짜(YYYY-MM-DD) 이전 통화는 처리하지 않음. 빈 값이면 전부 처리
    "start_date": "",
    # 한 번 실행할 때 받아쓰는 최대 개수 (최신 통화부터). 밀린 녹음은 다음 회차에 이어서 처리
    "max_transcribe_per_run": 20,
    # Claude 한 번 호출에 분석하는 스크립트 수, 한 회차에 호출하는 최대 횟수
    "analyze_batch_size": 10,
    "max_analyze_batches_per_run": 4,
    # Notion '📞 통화 기록' 데이터베이스의 data source ID. 빈 값이면 Notion 연동 안 함
    "notion_data_source_id": "",
    # 날짜와 시간이 정해진 약속을 Google Calendar에 등록할지
    "calendar_enabled": False,
    # Claude가 써도 되는 MCP 도구 (claude mcp list 의 이름 기준. "claude.ai Notion" → mcp__claude_ai_Notion)
    "extra_allowed_tools": [],
}

NOTION_SECTION = """## Notion: 통화마다 한 페이지
- 데이터베이스(data source) ID: `{ds}` (collection://{ds})
- 만들기 전에 이 데이터베이스에서 `스크립트 파일` 속성이 같은 페이지가 이미 있는지 확인해. 있으면 새로 만들지 마.
- 속성:
  - `제목`: "상대 · 핵심 한마디" (예: "엔우드 이경순 · 오일 129번 5L×2 주문")
  - `상대`, `한줄요약`
  - `통화일시`: 통화 시각 (datetime)
  - `분류`: 업무 / 개인 / 가족 / 금융·행정 / 광고·스팸 / 기타 중 하나
  - `중요도`: 높음 / 보통 / 낮음 중 하나 (돈·납기·가족 건강·약속은 높음, 단순 확인은 낮음)
  - `내 할 일`, `상대가 할 일`, `일정`: 짧게 한 줄씩, 없으면 비워 둬
  - `캘린더 등록`: 이번에 캘린더에 넣었으면 체크
  - `스크립트 파일`: 스크립트 파일명 그대로 (예: `2026-12-07_100813_이경순(㈜엔우드).txt`)
- 본문: 핵심 내용 불릿 몇 줄과 주의할 점. 광고·스팸은 본문 없이."""

CALENDAR_SECTION = """## Google Calendar: 확정된 약속만
- 기본 캘린더(primary)에 넣어.
- **날짜와 시작 시간이 둘 다 분명하고, 현재 시각 이후인 약속**만 등록해 (미팅, 방문, 병원, 학원 상담 등).
  "다음 주쯤", "시간 미정", 기한만 있는 할 일, 이미 지난 일정은 넣지 마. 그건 할 일 목록에만 남겨.
- 제목: `📞 <약속 내용> · <상대>`. 끝나는 시간을 모르면 1시간으로 잡아.
- 설명: 통화 한 줄 요약과 `출처: <스크립트 파일명>`.
- 참석자는 넣지 마 (다른 사람에게 초대 메일이 가지 않게).
- 넣기 전에 그날 일정을 조회해서 같은 시간대에 같은 내용이 이미 있으면 넣지 마."""


log = logging.getLogger("call_insights")


# ---------------------------------------------------------------- 설정/공통

def load_config(path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        cfg.update(json.loads(path.read_text(encoding="utf-8-sig")))
    return cfg


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(log_dir / "call_insights.log", encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stdout is not None:  # pythonw 에서는 콘솔이 없음
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)
    log.setLevel(logging.INFO)
    # pythonw(작업 스케줄러)에서는 stdout/stderr 가 없어서, 라이브러리가 출력하려다 죽을 수 있음
    if sys.stderr is None or sys.stdout is None:
        stream = open(log_dir / "console.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream


class Lock:
    """이전 회차가 아직 돌고 있으면 겹쳐 실행하지 않도록 막는다.
    OS 파일 잠금이라 PC 재시작이나 강제 종료로 프로세스가 죽으면 자동으로 풀린다."""

    def __init__(self, path: Path):
        self.path = path
        self.held = False
        self.fh = None

    def __enter__(self):
        self.fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.held = True
        except OSError:
            self.fh.close()
            self.fh = None
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()  # 닫으면 잠금도 풀림


def safe_name(text: str) -> str:
    text = re.sub(r'[\\/:*?"<>|]+', "_", text).strip(" ._")
    return text[:60] or "알수없음"


def parse_recording(path: Path) -> tuple[str, dt.datetime]:
    """파일명에서 상대 이름/번호와 통화 시각을 읽는다. 실패하면 파일 수정 시각을 쓴다."""
    stem = PREFIX_RE.sub("", path.stem).strip()
    m = STAMP_RE.match(stem)
    if m:
        try:
            when = dt.datetime.strptime(m["d"] + m["t"], "%y%m%d%H%M%S")
            return (m["name"].strip(" _-") or "알수없음"), when
        except ValueError:
            pass
    return (stem or "알수없음"), dt.datetime.fromtimestamp(path.stat().st_mtime)


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- 받아쓰기

def find_new_recordings(input_dir: Path, state: dict, start: dt.datetime | None) -> list[Path]:
    """아직 받아쓰지 않은 녹음을 최신 통화부터 돌려준다."""
    now = time.time()
    found = []
    for p in input_dir.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXT:
            continue
        key = str(p.relative_to(input_dir))
        if key in state:
            continue
        when = parse_recording(p)[1]
        if start and when < start:
            continue
        if now - p.stat().st_mtime < SETTLE_SECONDS:
            log.info("업로드 중일 수 있어 다음에 처리: %s", key)
            continue
        found.append((when, p))
    found.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in found]


def load_model(cfg: dict):
    from faster_whisper import WhisperModel

    log.info("모델 로드: %s (%s/%s)", cfg["model"], cfg["device"], cfg["compute_type"])
    return WhisperModel(
        cfg["model"],
        device=cfg["device"],
        compute_type=cfg["compute_type"],
        download_root=str(HERE / "models"),
    )


def keep_segment(seg) -> bool:
    text = seg.text.strip()
    if not text:
        return False
    if seg.no_speech_prob > 0.6 and seg.avg_logprob < -1.0:
        return False
    squashed = text.replace(" ", "")
    return not any(h.replace(" ", "") in squashed and len(squashed) < len(h) + 15 for h in HALLUCINATIONS)


def transcribe_one(model, src: Path, dest_dir: Path, cfg: dict) -> Path:
    who, when = parse_recording(src)
    started = time.time()
    segments, info = model.transcribe(
        str(src),
        language=cfg["language"] or None,
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=False,  # 같은 말이 반복 출력되는 현상을 줄임
    )
    lines = [f"[{fmt_ts(seg.start)}] {seg.text.strip()}" for seg in segments if keep_segment(seg)]

    out = dest_dir / f"{when:%Y-%m-%d_%H%M%S}_{safe_name(who)}.txt"
    header = [
        "# 통화 스크립트 (자동 받아쓰기, 화자 구분 없음)",
        f"상대: {who}",
        f"일시: {when:%Y-%m-%d %H:%M:%S}",
        f"길이: {int(info.duration // 60)}분 {int(info.duration % 60)}초",
        f"원본: {src.name}",
        "---",
    ]
    body = lines or ["(인식된 음성 없음)"]
    tmp = out.with_suffix(".tmp")
    tmp.write_text("\n".join(header + body) + "\n", encoding="utf-8")
    tmp.replace(out)
    log.info("받아쓰기 완료: %s → %s (%.0f초 걸림, 통화 %.0f초)", src.name, out.name,
             time.time() - started, info.duration)
    return out


def run_transcription(cfg: dict, root: Path) -> int:
    input_dir = Path(cfg["input_dir"])
    if not input_dir.is_dir():
        log.error("입력 폴더가 없습니다: %s (config.json 의 input_dir 확인)", input_dir)
        return 0
    dest_dir = root / "스크립트"
    dest_dir.mkdir(parents=True, exist_ok=True)
    state_path = root / ".state" / "transcribed.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}

    start = dt.datetime.strptime(cfg["start_date"], "%Y-%m-%d") if cfg["start_date"] else None
    todo = find_new_recordings(input_dir, state, start)
    if not todo:
        log.info("새 녹음 없음")
        return 0
    limit = int(cfg["max_transcribe_per_run"])
    if len(todo) > limit:
        log.info("받아쓸 녹음 %d개 중 최신 %d개만 이번에 처리 (나머지는 다음 회차)", len(todo), limit)
        todo = todo[:limit]
    else:
        log.info("새 녹음 %d개", len(todo))
    model = load_model(cfg)
    done = 0
    for src in todo:
        key = str(src.relative_to(input_dir))
        try:
            out = transcribe_one(model, src, dest_dir, cfg)
            state[key] = out.name
            done += 1
        except Exception:
            log.exception("받아쓰기 실패 (다음 회차에 재시도): %s", key)
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return done


# ---------------------------------------------------------------- 분석 (Claude)

def pending_analysis(root: Path, start_date: str = "") -> list[Path]:
    """아직 요약이 없는 스크립트 (통화 시각순). start_date 이전 통화는 제외."""
    scripts = sorted((root / "스크립트").glob("*.txt"))
    summaries = root / "요약"
    out = []
    for p in scripts:
        m = SCRIPT_DATE_RE.match(p.name)
        if start_date and m and m.group(1) < start_date:
            continue
        if not (summaries / f"{p.stem}.md").exists():
            out.append(p)
    return out


def run_analysis(cfg: dict, root: Path) -> None:
    if not pending_analysis(root, cfg["start_date"]):
        log.info("분석할 스크립트 없음")
        return
    exe = shutil.which(cfg["claude_command"])
    if not exe:  # PATH에 없으면 Claude Code 기본 설치 위치에서 찾기
        default = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        exe = str(default) if default.exists() else None
    if not exe:
        log.error("claude 명령을 찾을 수 없어 분석을 건너뜁니다 (README의 'Claude Code 설치' 참고)")
        return
    for sub in ("요약", "사람별", "일일요약"):
        (root / sub).mkdir(exist_ok=True)
    for _ in range(int(cfg["max_analyze_batches_per_run"])):
        todo = pending_analysis(root, cfg["start_date"])[: int(cfg["analyze_batch_size"])]
        if not todo or not analyze_batch(cfg, root, exe, todo):
            break


def analyze_batch(cfg: dict, root: Path, exe: str, todo: list[Path]) -> bool:
    """스크립트 몇 개를 Claude로 분석. 실패하면 False (남은 건 다음 회차에 재시도)."""
    guide = (HERE / "ANALYZE.md").read_text(encoding="utf-8")
    ds = cfg["notion_data_source_id"]
    if ds or cfg["calendar_enabled"]:
        guide += "\n\n" + (HERE / "INTEGRATIONS.md").read_text(encoding="utf-8").format(
            notion_section=NOTION_SECTION.format(ds=ds) if ds else "",
            calendar_section=CALENDAR_SECTION if cfg["calendar_enabled"] else "",
        )
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    prompt = (
        f"{guide}\n\n---\n현재 시각: {now}\n"
        f"이번에 분석할 스크립트 ({len(todo)}개, 현재 폴더 기준 경로):\n"
        + "\n".join(f"- 스크립트/{p.name}" for p in todo)
    )
    cmd = [exe, "-p", "--permission-mode", "acceptEdits",
           "--allowedTools", "Read", "Write", "Edit", "Glob", "Grep", *cfg["extra_allowed_tools"]]
    before = len(pending_analysis(root, cfg["start_date"]))
    log.info("Claude 분석 시작: %d개 (분석 대기 전체 %d개)", len(todo), before)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(cmd, input=prompt, cwd=root, capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             timeout=cfg["claude_timeout_minutes"] * 60, creationflags=flags)
    except subprocess.TimeoutExpired:
        log.error("Claude 분석 시간 초과 (다음 회차에 이어서 처리)")
        return False
    if res.returncode != 0:
        log.error("Claude 분석 실패 (코드 %s): %s", res.returncode, (res.stderr or res.stdout)[-2000:])
        return False
    left = len(pending_analysis(root, cfg["start_date"]))
    log.info("Claude 분석 끝 (남은 스크립트 %d개). 응답 끝부분: %s", left, res.stdout.strip()[-500:])
    return left < before


# ---------------------------------------------------------------- main

def dry_run(cfg: dict, root: Path) -> int:
    input_dir = Path(cfg["input_dir"])
    state_path = root / ".state" / "transcribed.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    start = dt.datetime.strptime(cfg["start_date"], "%Y-%m-%d") if cfg["start_date"] else None
    audio = [p for p in input_dir.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT]
    todo = find_new_recordings(input_dir, state, start)
    print(f"녹음 파일 전체: {len(audio)}개 / start_date: {cfg['start_date'] or '(없음)'}")
    print(f"받아쓸 대상: {len(todo)}개 (한 회차에 최대 {cfg['max_transcribe_per_run']}개)")
    for p in todo[:15]:
        who, when = parse_recording(p)
        print(f"  {when:%Y-%m-%d %H:%M}  {who}  ←  {p.name}")
    print("파일명 예시 (날짜를 읽는 방식 확인용):")
    for p in audio[:5]:
        who, when = parse_recording(p)
        print(f"  {p.name}  →  {when:%Y-%m-%d %H:%M} / {who}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="통화 녹음 받아쓰기 + 분석")
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--no-analysis", action="store_true", help="받아쓰기만 하고 분석은 건너뜀")
    ap.add_argument("--download-model", action="store_true", help="모델만 미리 받고 끝냄 (설치 때 사용)")
    ap.add_argument("--dry-run", action="store_true", help="처리할 녹음 목록만 보여주고 아무것도 하지 않음")
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    if args.download_model:
        logging.basicConfig(level=logging.INFO)
        load_model(cfg)
        print("모델 준비 완료")
        return 0
    root = Path(cfg["output_root"])
    if args.dry_run:
        return dry_run(cfg, root)
    root.mkdir(parents=True, exist_ok=True)
    setup_logging(HERE / "logs")

    log.info("===== 실행 시작 (pid %d) =====", os.getpid())
    with Lock(HERE / "logs" / "run.lock") as lock:
        if not lock.held:
            log.info("이전 회차가 아직 실행 중이라 이번 회차는 건너뜀")
            return 0
        try:
            run_transcription(cfg, root)
            if cfg["run_analysis"] and not args.no_analysis:
                run_analysis(cfg, root)
        except Exception:
            log.exception("예상하지 못한 오류")
            return 1
    log.info("===== 실행 끝 =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
