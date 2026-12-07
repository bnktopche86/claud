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
# 갤럭시 통화 녹음 파일명 예: "통화 녹음 홍길동_261207_143015.m4a", "Call recording 01012345678_261207_143015.m4a"
PREFIX_RE = re.compile(r"^(통화\s*녹음|call\s*recording)\s*", re.IGNORECASE)
STAMP_RE = re.compile(r"^(?P<name>.*?)[_\s-]*(?P<d>\d{6})[_\s-](?P<t>\d{6})$")
# Whisper가 무음 구간에서 지어내는 대표적인 문구 (유튜브 자막 학습 흔적)
HALLUCINATIONS = (
    "다음 영상에서 만나요", "시청해 주셔서 감사합니다", "시청해주셔서 감사합니다",
    "구독과 좋아요", "구독 좋아요", "좋아요와 구독", "자막 제공", "자막 by", "MBC 뉴스",
)
SETTLE_SECONDS = 120  # 업로드 중일 수 있는 최근 파일은 다음 회차에 처리
LOCK_STALE_SECONDS = 3 * 3600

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
}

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


class Lock:
    """이전 회차가 아직 돌고 있으면 겹쳐 실행하지 않도록 막는다."""

    def __init__(self, path: Path):
        self.path = path
        self.held = False

    def __enter__(self):
        if self.path.exists() and time.time() - self.path.stat().st_mtime < LOCK_STALE_SECONDS:
            return self
        self.path.write_text(str(os.getpid()), encoding="utf-8")
        self.held = True
        return self

    def __exit__(self, *exc):
        if self.held:
            self.path.unlink(missing_ok=True)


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

def find_new_recordings(input_dir: Path, state: dict) -> list[Path]:
    now = time.time()
    found = []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXT:
            continue
        key = str(p.relative_to(input_dir))
        if key in state:
            continue
        if now - p.stat().st_mtime < SETTLE_SECONDS:
            log.info("업로드 중일 수 있어 다음에 처리: %s", key)
            continue
        found.append(p)
    return found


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

    todo = find_new_recordings(input_dir, state)
    if not todo:
        log.info("새 녹음 없음")
        return 0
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

def pending_analysis(root: Path) -> list[Path]:
    scripts = sorted((root / "스크립트").glob("*.txt"))
    summaries = root / "요약"
    return [p for p in scripts if not (summaries / f"{p.stem}.md").exists()]


def run_analysis(cfg: dict, root: Path) -> None:
    todo = pending_analysis(root)
    if not todo:
        log.info("분석할 스크립트 없음")
        return
    exe = shutil.which(cfg["claude_command"])
    if not exe:
        log.error("claude 명령을 찾을 수 없어 분석을 건너뜁니다 (README의 'Claude Code 설치' 참고)")
        return
    for sub in ("요약", "사람별", "일일요약"):
        (root / sub).mkdir(exist_ok=True)

    guide = (HERE / "ANALYZE.md").read_text(encoding="utf-8")
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    prompt = (
        f"{guide}\n\n---\n현재 시각: {now}\n"
        f"이번에 분석할 스크립트 ({len(todo)}개, 현재 폴더 기준 경로):\n"
        + "\n".join(f"- 스크립트/{p.name}" for p in todo)
    )
    cmd = [exe, "-p", "--permission-mode", "acceptEdits",
           "--allowedTools", "Read", "Write", "Edit", "Glob", "Grep"]
    log.info("Claude 분석 시작: %d개", len(todo))
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(cmd, input=prompt, cwd=root, capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             timeout=cfg["claude_timeout_minutes"] * 60, creationflags=flags)
    except subprocess.TimeoutExpired:
        log.error("Claude 분석 시간 초과 (다음 회차에 이어서 처리)")
        return
    if res.returncode != 0:
        log.error("Claude 분석 실패 (코드 %s): %s", res.returncode, (res.stderr or res.stdout)[-2000:])
        return
    left = len(pending_analysis(root))
    log.info("Claude 분석 끝 (남은 스크립트 %d개). 응답 끝부분: %s", left, res.stdout.strip()[-500:])


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="통화 녹음 받아쓰기 + 분석")
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--no-analysis", action="store_true", help="받아쓰기만 하고 분석은 건너뜀")
    ap.add_argument("--download-model", action="store_true", help="모델만 미리 받고 끝냄 (설치 때 사용)")
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    if args.download_model:
        logging.basicConfig(level=logging.INFO)
        load_model(cfg)
        print("모델 준비 완료")
        return 0
    root = Path(cfg["output_root"])
    root.mkdir(parents=True, exist_ok=True)
    setup_logging(HERE / "logs")

    with Lock(HERE / "logs" / "running.lock") as lock:
        if not lock.held:
            log.info("이전 회차가 아직 실행 중이라 이번 회차는 건너뜀")
            return 0
        run_transcription(cfg, root)
        if cfg["run_analysis"] and not args.no_analysis:
            run_analysis(cfg, root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
