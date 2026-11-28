# 수업 메일을 먼저 알려 주는 학업 비서

Antigravity 앱에서 수업 메일을 챙기라고 한 번 맡긴 뒤, 강의계획서로 만든 퀴즈를 풉니다. 퀴즈에 답하기 전에 가상의 교수 메일을 넣으면 비서가 먼저 제출 기한을 알려 주고 할 일에 남깁니다. 앱에 로그인하고 모의 메일로 실습하므로 별도 모델 API 키와 Gmail 계정 연결 없이 따라 할 수 있습니다.

## 1. 코드와 실습 환경 준비

[Antigravity 앱](https://antigravity.google/download), Git, Python 3.11 이상이 필요합니다. 아래는 macOS/Linux 터미널 기준입니다. Windows PowerShell에서는 `python3` 대신 `py -3`를 쓰고, 모든 `.venv/bin/python`을 `.\.venv\Scripts\python.exe`로 바꿉니다. 줄 끝의 `\`를 빼고 명령 하나를 한 줄에 입력합니다.

```sh
git clone https://github.com/KCU-Hub/antigravity-assistant-workshop.git
cd antigravity-assistant-workshop
python3 -m venv .venv
.venv/bin/python -m pip install -r examples/study_assistant/requirements.txt
```

이미 클론했다면 저장소 루트로 이동해 최신 `main`인지 확인하고, 새로 추가된 실습 의존성을 설치합니다.

## 2. Antigravity에서 새 대화 열기

1. **Projects → 폴더 추가 아이콘 → 로컬 폴더 추가**로 방금 받은 `antigravity-assistant-workshop` 폴더를 엽니다. 그 프로젝트 옆 **+**로 새 대화를 만듭니다.
2. 첫 메시지로 “`.agents/agents/workshop-assistant.md`를 읽어 줘. 역할을 읽었으면 연결 준비가 됐다고 알려 줘.”를 보냅니다.
3. 대화 오른쪽 위 **More actions (⋯) → Copy → Conversation ID**에서 대화 ID를 복사합니다. 터미널에서 `여기에-복사한-대화-ID`를 이 값으로 바꿔 아래 명령을 실행합니다.

```sh
.venv/bin/python -m examples.study_assistant install --mcp --mock-mail --interval 5 \
  --conversation '여기에-복사한-대화-ID'
```

앱을 완전히 종료했다가 다시 연 뒤 같은 대화를 엽니다. 개발자용 화면에서는 **Customizations → Installed → MCP Servers**에서 `kcu-study-assistant`를 확인할 수 있습니다. 화면 구성에 따라 목록이 숨겨져 있어도 설치한 도구를 사용할 수 있습니다. 앱이 도구 실행 승인을 요청하면 이번 실습에 필요한 호출을 확인하고 허용합니다. [앱 화면 설정](https://antigravity.google/docs/settings) · [MCP 권한](https://antigravity.google/docs/mcp)

## 3. 수업을 맡기고 메일 보내기

대화에 아래 메시지를 보냅니다.

> 역할 파일을 따라 자료구조 수업 메일을 챙겨 줘. 학습 비서 MCP에 이 과목을 등록해 줘. 제출 요청이 오면 기한을 먼저 알려 주고 별도 할 일로 저장해 줘. 강의자료는 `examples/study_assistant/materials`에 있어.

비서가 등록을 마치면 첫 퀴즈를 요청합니다.

> 강의계획서와 강의자료로 복습 퀴즈 세 문제를 준비해 줘. 첫 문제만 보여 주고 내 답을 기다려 줘.

첫 문제가 나온 뒤 터미널에서 앞서 연결한 대화 ID를 넣고 실행합니다.

```sh
.venv/bin/python -m examples.study_assistant sample-mail \
  --conversation '여기에-복사한-대화-ID' deadline
```

명령은 로컬 받은편지함에 모의 메일을 넣습니다. 잠시 뒤 앱에서 분담표 제출 기한과 별도 할 일 안내가 뜨면 첫 문제에 답합니다. “제출 관련해서 맡긴 일 중에 뭐가 남았어?”라고 물어 저장된 항목을 확인할 수 있습니다.

## 새 대화로 바꾸기

알림은 설치할 때 지정한 대화에 도착합니다. 새 프로젝트 대화에서 선제 알림을 받으려면 기존 시연 대화의 이벤트 전달을 아래 명령으로 끈 뒤, 2~3단계를 **새 대화 ID**로 반복합니다. 각 시연 대화의 데이터베이스는 별도 파일로 남습니다. `kcu-study-assistant` MCP는 마지막으로 연결한 대화의 데이터베이스를 가리킵니다.

```sh
.venv/bin/python -m examples.study_assistant disable \
  --conversation '기존-대화-ID'
```

실습을 종료할 때도 같은 명령에 현재 대화 ID를 넣습니다. 데이터베이스와 MCP 설정은 보존되고, 앱을 다시 열면 백그라운드 이벤트 전달이 중지됩니다.

## 어떻게 동작하나요?

```mermaid
flowchart LR
    Mail["모의 교수 메일"] --> DB[("로컬 SQLite")]
    Calendar["선택 연결 · 개인 캘린더"] --> Worker["Python 사이드카"]
    DB -->|"새 메일 확인"| Worker
    Worker -->|"이벤트 원문 저장"| DB
    Worker -->|"대화 ID로 알림 전달"| App["Antigravity 시연 대화"]
    Materials["강의계획서·강의자료"] --> App
    App -->|"원문 조회 · 할 일 저장"| MCP["학습 비서 MCP"]
    MCP <-->|"알림 · 업무 기록"| DB
    App -->|"제출 기한 안내 · 퀴즈 이어가기"| Student["학생"]
```

- **사이드카**가 새 이벤트를 감지합니다. 알림 원문은 SQLite에 저장하고 `agentapi send-message`로 지정된 대화에 알림 번호를 보냅니다. [이벤트 전달 코드](worker.py) · [Antigravity 사이드카](https://antigravity.google/docs/sidecars)
- **Antigravity 안의 비서**가 `read_notice`로 원문을 읽고, 제출 요청을 별도 할 일로 판단해 `save_follow_up`으로 저장합니다. 시연 대화에서 퀴즈는 기존 흐름으로 계속 진행합니다. [역할 파일](../../.agents/agents/workshop-assistant.md) · [MCP 도구](mcp_server.py)
- **SQLite**는 이벤트 처리 상태와 할 일을 로컬의 `.workshop/study-assistant/`에 저장합니다. 앱을 다시 열고 같은 대화에서 남은 일을 조회할 수 있습니다. [업무·알림 저장 코드](mcp_server.py)

## 선택 실습

### 개인 캘린더 추가

시연용 일정이 필요하면 아래 명령으로 시험 일정이 들어 있는 SQLite 파일을 만듭니다. 직접 만든 캘린더를 연결하려면 같은 스키마의 SQLite 파일을 지정합니다. 설치 단계의 명령에 `--calendar .workshop/demo-calendar.sqlite3`를 추가한 뒤 앱을 다시 열고 수업을 맡기면, 비서가 가까운 시험을 먼저 알려 줍니다.

```sh
.venv/bin/python -m examples.study_assistant sample-calendar .workshop/demo-calendar.sqlite3
```

`sample-mail` 명령 끝에 `scope`를 넣으면 같은 과목 시험 범위 정정을, `unrelated`를 넣으면 다른 과목 공지를 연습할 수 있습니다.

### 업무 등록과 이어가기

“발표 자료 세 개를 검토해야 해. 첫 번째 자료를 읽었어. 진행을 기록해 줘”라고 맡긴 뒤, “발표 자료 검토 어디까지 했어? 두 번째도 마쳤으니 반영해 줘”라고 해 보세요. 같은 업무 번호로 목표와 진행이 갱신되는지 확인합니다.

### Gmail 연결

실제 Gmail 연결을 실습하려면 Google Cloud에서 Gmail API를 켠 데스크톱 OAuth 클라이언트 JSON과 시연용 계정을 준비합니다. 이 연동은 Gmail을 읽기 전용으로 승인하며, 지정한 발신자의 새 메일을 확인합니다. [Gmail API 설정](https://developers.google.com/workspace/gmail/api/quickstart/python)

```sh
.venv/bin/python -m examples.study_assistant authorize-gmail \
  --client .workshop/gmail-client.json --token .workshop/gmail-token.json
.venv/bin/python -m examples.study_assistant install --mcp \
  --conversation '여기에-복사한-대화-ID' \
  --gmail-token .workshop/gmail-token.json --sender professor@example.com
```

발신자 주소는 승인된 시연용 주소로 바꿉니다. 앱을 다시 열고 과목을 맡긴 뒤부터 수신을 확인합니다.

## 알림이 안 뜰 때

- 대화 오른쪽 위 메뉴에서 복사한 ID와 `install`, `sample-mail`에 넣은 ID가 같은지 확인합니다.
- 비서가 자료구조 수업 등록을 마쳤는지 확인합니다. 도구 승인 요청이 열려 있다면 그 호출부터 확인합니다.
- 설치 뒤 앱을 완전히 닫았다가 다시 열었는지 확인합니다. 시연의 확인 주기는 5초이며, 앱이 답을 만드는 데 추가 시간이 걸릴 수 있습니다.
- 이벤트 감지와 MCP를 모델 호출 없이 검증하려면 `.venv/bin/python -m unittest discover -s tests -v`를 실행합니다.
