# 통화 인사이트 (Call Insights)

갤럭시 통화 녹음을 PC에서 1시간마다 **자동으로 받아쓰고**, Claude가 **할 일, 약속, 일정을 정리**해서
Google Drive에 쌓아 줍니다.

```
[갤럭시] 통화 자동 녹음 (.m4a)
   │  Autosync 앱이 Drive에 업로드
   ▼
[Google Drive] 통화녹음/
   │  PC의 Google Drive 앱이 동기화 (G:\내 드라이브\통화녹음)
   ▼
[Windows PC] 작업 스케줄러가 1시간마다 call_insights.py 실행
   ├─ Whisper(large-v3-turbo)로 받아쓰기   → 통화분석/스크립트/
   └─ Claude Code(claude -p)로 분석        → 통화분석/요약, 할일.md, 사람별, 일일요약
   ▼
[Google Drive] 통화분석/  ← 폰이나 PC 어디서든 확인
```

## 결과물 (Google Drive `통화분석` 폴더)
| 위치 | 내용 |
|---|---|
| `할일.md` | **모든 통화의 할 일을 모은 목록.** 기한별로 나뉘고 상대가 해주기로 한 것도 따로 모아 둠. 직접 `[x]`로 체크하면 그대로 유지됨 |
| `일일요약/날짜.md` | 그날 통화 목록과 "오늘 꼭 챙길 것" |
| `요약/` | 통화별 요약: 핵심 내용, 약속, 일정, 금액·조건, 후속 조치 |
| `사람별/이름.md` | 사람별 통화 이력과 그 사람에 대해 알게 된 것 |
| `스크립트/` | 받아쓰기 원문 |

---

## 설치 (한 번만)

### 1. 갤럭시
1. **전화 앱 → ⋮ → 설정 → 통화 녹음 → 통화 자동 녹음** 켜기 (모든 통화)
2. Play 스토어에서 **Autosync for Google Drive** 설치 후 구글 계정으로 로그인
3. 폴더 연결 추가
   - 휴대폰 폴더: `내장 메모리/Recordings/Call`
   - Drive 폴더: `통화녹음` (새로 만들기)
   - 동기화 방식: **업로드만 (Upload only)**
4. Autosync 설정에서 자동 동기화를 켜고, 휴대폰 설정에서 Autosync의 **배터리 최적화를 끄기**
   - 무료 버전은 큰 파일에 제한이 있을 수 있어요. 긴 통화가 안 올라가면 유료 업그레이드를 고려하세요.

### 2. PC 준비
1. **Google Drive 데스크톱 앱** 설치: https://www.google.com/drive/download/
   - 로그인하면 탐색기에 `G:\내 드라이브`가 생깁니다. 드라이브 문자나 폴더 이름이 다르면 3단계에서 고쳐 주세요.
   - `통화녹음` 폴더를 우클릭한 뒤 **오프라인 사용 가능**을 켜 두면 더 빠릅니다.
2. **Python 3.11~3.13** 설치: https://www.python.org/downloads/windows/
   - 설치 화면에서 **"Add python.exe to PATH"를 꼭 체크**하세요.
3. **Claude Code (명령줄)** 설치: PowerShell에서
   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```
   설치 후 `claude`를 한 번 실행해서 로그인해 두세요. Git for Windows를 설치하라고 나오면 설치하세요.

### 3. 이 폴더 설정
1. 이 `call-insights` 폴더를 PC의 원하는 위치에 둡니다 (예: `C:\CallInsights`).
2. `config.json`을 메모장으로 열고 경로를 확인합니다:
   - `input_dir`: Drive의 통화녹음 폴더 (예: `G:\\내 드라이브\\통화녹음`)
   - `output_root`: 결과를 쌓을 폴더 (예: `G:\\내 드라이브\\통화분석`)
   - JSON이라 `\`를 **두 번** (`\\`) 써야 합니다.
3. 이 폴더에서 PowerShell을 열고 실행합니다:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
   받아쓰기 엔진 설치, 모델 다운로드(약 1.6GB, 한 번만), 1시간마다 도는 예약 작업 등록까지 자동으로 합니다.

### 4. 확인
- 2분 뒤 첫 실행이 시작됩니다. 진행 상황은 `logs\call_insights.log`에서 볼 수 있어요.
- 바로 돌려 보려면: `python call_insights.py`
- 받아쓰기만 해 보려면: `python call_insights.py --no-analysis`
- 무엇을 처리할지 미리 보려면 (아무것도 바꾸지 않음): `python call_insights.py --dry-run`

### 처리 범위 설정 (`config.json`)
| 항목 | 기본값 | 설명 |
|---|---|---|
| `start_date` | `2026-12-07` | 이 날짜 이전 통화는 처리하지 않음. 빈 값 `""`이면 전부 처리 |
| `max_transcribe_per_run` | `20` | 한 번에 받아쓰는 최대 개수 (최신 통화부터). 나머지는 다음 회차에 |
| `analyze_batch_size` | `10` | Claude 한 번 호출에 분석하는 스크립트 수 |
| `max_analyze_batches_per_run` | `4` | 한 회차에 Claude를 부르는 최대 횟수 |

통화 날짜는 파일명(`통화 녹음 이름_YYMMDD_HHMMSS.m4a`)에서 읽어요. 형식이 다르면 파일 수정 시각을 대신 써요.

---

## 알아두기
- **PC는 켜져 있고 로그인된 상태**여야 합니다 (절전 모드는 괜찮지만 최대 절전이나 로그아웃 상태에서는 멈춰요).
- **속도:** 클라우드 테스트(CPU 4코어)에서 1분짜리 통화를 받아쓰는 데 약 14초 걸렸어요. PC 사양에 따라 달라집니다.
- **NVIDIA 그래픽카드가 있다면** `config.json`에서 `"device": "cuda"`, `"compute_type": "float16"`으로 바꾸면 훨씬 빨라요. CUDA 12와 cuDNN 9가 설치되어 있어야 합니다. 오류가 나면 `cpu`로 되돌리세요.
- **화자 구분이 없어요.** Claude가 대화 흐름으로 누가 말했는지 추정하고, 불확실하면 "(화자 추정)"이라고 표시합니다.
- 받아쓰기는 끝났는데 분석에 실패한 통화는 다음 회차에 자동으로 다시 시도합니다.
- 분석 방식을 바꾸고 싶으면 `ANALYZE.md`를 고치면 됩니다 (분류 기준, 요약 형식 등).
- 예약 작업 끄기: 작업 스케줄러에서 `CallInsights`를 사용 안 함으로 바꾸거나, PowerShell에서 `Unregister-ScheduledTask CallInsights`.
- 통화 내용에는 상대방 개인정보가 들어 있어요. `통화분석` 폴더를 다른 사람과 공유하지 마세요.
