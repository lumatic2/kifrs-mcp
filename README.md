# kifrs-mcp

Claude나 GPT가 K-IFRS와 일반기업회계기준을 직접 찾아 읽게 하는 MCP 서버입니다. 기억으로 답하는 대신 문단을 열어 보고 문단 번호를 댈 수 있습니다.

기준서에서 무작위로 고른 문단으로 질문 60개를 만들어 네 모델에게 풀게 했습니다. 근거 문단을 맞힌 수는 이렇습니다.

| 60문항 가운데 | 기억만 | kifrs-mcp로 찾아 읽고 |
| --- | ---: | ---: |
| Claude Opus 5.6 | 40 | 60 |
| Claude Sonnet 5.6 | 39 | 59 |
| Claude Haiku 5.5 | 17 | 49 |
| GPT-6.3 Astra | 36 | 60 |

2026년 12월 26일에 문항마다 한 번씩 푼 점수입니다. 시험을 치른 방법과 AI가 기준서를 펼쳐 답하는 모습은 [K-IFRS 도서관](https://kifrs.askewly.com)에서 볼 수 있습니다.

## 설치

[uv](https://docs.astral.sh/uv/)와 git이 필요합니다.

```
uv tool install git+https://github.com/lumatic2/kifrs-mcp
kifrs-mcp setup
claude mcp add kifrs -- kifrs-mcp
```

`setup`은 한국회계기준원 공개 게시판에서 기준서 PDF를 1초 간격으로 받아 내 PC에 색인합니다. 6분쯤 걸리고 디스크를 100MB 씁니다. 끊기면 같은 명령을 다시 부르세요. 이어서 합니다.

`kifrs-mcp`를 찾을 수 없다고 나오면 `uv tool update-shell`을 부르고 터미널을 새로 여세요. Windows 11, macOS 27, Ubuntu 24.04(WSL)에서 확인했습니다.

이미 받아 둔 PDF가 있으면 `kifrs-mcp setup --pdf-dir <폴더>`로 색인합니다. 폴더는 `kifrs/1116/파일.pdf`, `gaap/제13장_리스/파일.pdf`, `special/5002/파일.pdf`처럼 놓여 있어야 합니다.

## 붙이기

Claude Code에는 위의 셋째 줄로 붙입니다. 모든 폴더에서 쓰려면 `claude mcp add --scope user kifrs -- kifrs-mcp`로 붙입니다.

GPT는 Codex에 붙입니다.

```
codex mcp add kifrs -- kifrs-mcp
```

그 밖의 MCP 클라이언트에는 `kifrs-mcp`를 인자 없이 실행하는 stdio 서버로 등록합니다.

## 도구

모두 읽기 전용입니다.

| 도구 | 하는 일 |
| --- | --- |
| `list_standards` | 색인한 기준서 목록 |
| `search` | 본문의 단어로 찾기. 기준서 하나로 좁히기 |
| `list_sections` | 기준서 하나의 절 차례 |
| `get_paragraph` | 문단 하나 읽기 |
| `get_context` | 문단과 앞뒤 문단 읽기 |

검색은 뜻이 아니라 단어로 찾습니다. 본문에 나올 법한 회계 용어를 넣어야 잘 찾습니다.

## 원문이 저장소에 없는 이유

기준서 본문은 저작권이 있어 나눠 줄 수 없습니다. 이 저장소에는 코드만 있고, 원문은 각자 PC에서 받아 `~/.kifrs-mcp`에만 둡니다. 다른 곳에 두려면 환경변수 `KIFRS_HOME`에 폴더를 적습니다. 서버에도 같은 값을 줘야 합니다.

## 빠진 것

일반기업회계기준 제9장(조인트벤처 투자)은 공개된 PDF가 스캔본이라 글자를 읽을 수 없어 빠집니다. PDF에서 문단을 자동으로 나누므로 잘못 나뉜 곳이 있을 수 있습니다. 절 제목도 일부 빠지고, 빠진 제목은 앞 문단 끝에 붙어 나옵니다. 중요한 판단은 원문으로 확인하세요.

## 바뀐 기준서 확인

```
kifrs-mcp check
```

빠진 기준서와 한국회계기준원에서 바뀐 기준서를 알려 줍니다. 바뀐 것이 있으면 `kifrs-mcp setup`을 다시 부르세요. 바뀐 것만 새로 받아 색인합니다. `--pdf-dir`로 색인했다면 같은 이름으로 다시 올라온 PDF는 알아보지 못합니다.

## 라이선스

코드는 MIT입니다. 내려받은 기준서에는 적용되지 않습니다.
