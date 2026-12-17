# 나만의 용돈 기입장 (`budget_app`)

Python 표준 라이브러리만으로 구현한 파일 기반 콘솔 가계부 CLI 애플리케이션입니다.  
제너레이터(`yield`) 기반 스트리밍 처리, 데코레이터를 활용한 공통 관심사 분리, 타입 힌트, 임시 파일 + `os.replace()` 기반 원자적 저장을 적용해 데이터 안전성과 유지보수성을 확보했습니다.

---

## 1. 실행 환경 및 특징

- **권장 Python 버전**: Python 3.10 이상 (Python 3.9 환경에서도 호환)
- **의존성**: 외부 라이브러리 없이 **Python 표준 라이브러리만 사용**
- **모듈 구조**:
  - `budget_app/__main__.py`: `python -m budget_app` 진입점
  - `budget_app/cli.py`: 옵션 정규화(`-option` / `--option` 모두 지원), `argparse` 서브커맨드, 대화형 입력 처리
  - `budget_app/service.py`: 비즈니스 로직, 입력 검증, 스트리밍 검색/요약, CSV import/export, 백업/반복 내역
  - `budget_app/storage.py`: `yield` 기반 JSONL 스트리밍 I/O, 원자적 파일 교체(`atomic_transform_jsonl`), 리포지토리 클래스
  - `budget_app/models.py`: `dataclass` 데이터 모델(`Transaction`, `Category`, `Budget`, `RecurringRule`, `MonthlySummary`) 및 검증 함수
  - `budget_app/decorators.py`: `@handle_cli_errors`, `@log_execution`, `@measure_time` 데코레이터
  - `budget_app/formatter.py`: East Asian Wide 문자 폭을 반영한 순수 표준 라이브러리 콘솔 테이블 정렬 포맷터
  - `budget_app/exceptions.py`: 원인(`message`)과 해결 힌트(`hint`)를 포함하는 계층형 예외 클래스

---

## 2. 실행 방법

프로젝트 루트 디렉토리에서 실행합니다.

```bash
python -m budget_app <command> [options]
```

모든 명령어는 `-help`(또는 `--help`, `-h`)로 사용 방법을 확인할 수 있습니다.

```bash
python -m budget_app -help
python -m budget_app add -help
python -m budget_app summary -help
```

- 옵션 표기는 `-limit` / `--limit`, `-from` / `--from`, `-month` / `--month`, `-data-dir` / `--data-dir`처럼 단일 대시(`-`)와 이중 대시(`--`)를 모두 지원합니다.
- 오류 발생 시 스택트레이스를 출력하지 않고 `[오류]`와 `[힌트]`를 출력한 뒤 `0`이 아닌 종료 코드로 종료합니다.

---

## 3. 저장 파일 위치 및 형식

- **기본 저장 폴더**: `./data`
- **경로 변경 옵션**: `--data-dir <경로>` 또는 `-data-dir <경로>` (명령 앞/뒤 모두 가능)
- **저장 포맷**: **JSONL** (UTF-8, 한 줄당 JSON 객체 1개)
- **초기 실행 동작**:
  - 저장 파일이 존재하지 않으면 첫 실행 시 데이터 폴더와 아래 4개의 파일을 자동 생성하고 초기화 안내 메시지를 출력합니다.
  - `categories.jsonl`이 처음 생성될 때 기본 카테고리(`food`, `transport`, `rent`, `utilities`, `shopping`, `health`, `entertainment`, `salary`, `allowance`, `etc`)가 자동 등록됩니다.
  - 만약 사용자가 모든 카테고리를 삭제해 카테고리 목록이 비어 있는 경우, 거래 추가(`add`) 및 `import`를 막고 `category add`를 먼저 실행하도록 안내합니다.

| 파일명 | 역할 | 저장 스키마 (JSONL 한 줄 예시) |
| --- | --- | --- |
| `transactions.jsonl` | 수입/지출 거래 내역 | `{"id": "TX-000001", "type": "expense", "date": "2024-01-15", "amount": 15000, "category": "food", "memo": "점심", "tags": ["meal"]}` |
| `categories.jsonl` | 등록된 카테고리 목록 | `{"name": "food"}` |
| `budgets.jsonl` | 월별 예산 설정 | `{"month": "2024-01", "amount": 500000}` |
| `recurring.jsonl` | 반복 거래 규칙 (보너스) | `{"id": "REC-000001", "type": "expense", "day": 25, "category": "rent", "amount": 500000, "memo": "월세", "tags": ["fixed"], "applied_months": ["2024-01"]}` |

*(실행 로그는 데이터 폴더 내 `budget_app.log`에 기록됩니다.)*

---

## 4. 주요 명령 예시

### 거래 추가 (`add` - 대화형)

```bash
python -m budget_app add
```

```text
날짜(YYYY-MM-DD): 2024-01-15
타입(income/expense): expense
카테고리: food
금액(양수): 15000
메모(선택): 점심
태그(쉼표로 구분, 없으면 엔터): meal
[저장 완료] id=TX-000001
```

### 거래 목록 (`list` - 최신순, 제너레이터 스트리밍 + Bounded Heap)

```bash
python -m budget_app list --limit 10
# 또는
python -m budget_app list -limit 10
```

### 거래 검색 (`search` - 최신순, 제너레이터 필터 파이프라인)

```bash
python -m budget_app search --from 2024-01-01 --to 2024-01-31 --type expense --category food --q 점심 --tag meal
```

### 월별 요약 (`summary`)

```bash
python -m budget_app summary --month 2024-01 --top 3
```

- 총 수입, 총 지출, 잔액(`총수입 - 총지출`), 카테고리별 지출 TOP N을 출력합니다.
- 해당 월 예산이 설정되어 있으면 예산 대비 사용률(%)과 초과 여부(`[경고]`)를 함께 표시합니다.
- 해당 월 거래가 없으면 `데이터 없음`을 명확히 출력합니다.

### 예산 설정 및 조회 (`budget`)

```bash
python -m budget_app budget set --month 2024-01 --amount 500000
python -m budget_app budget show --month 2024-01
python -m budget_app budget list
```

### 카테고리 관리 (`category`)

```bash
python -m budget_app category add                 # 대화형 입력
python -m budget_app category add coffee          # 인자 입력
python -m budget_app category list
python -m budget_app category remove coffee       # 사용 중인 내역이 있으면 삭제 차단
python -m budget_app category remove coffee --replace-with food   # 기존 내역을 food로 이동 후 삭제
```

### 거래 수정 (`update` - 옵션 기반 고정)

이 프로그램의 `update` 명령은 **옵션 기반 방식**으로 고정되어 있습니다.

```bash
python -m budget_app update --id TX-000001 --amount 18000 --memo "점심 회식" --tags "meal,team"
```

- 수정 가능한 옵션: `--date`, `--type`, `--category`, `--amount`, `--memo`, `--tags`
- 임시 파일 기록 후 `os.replace()`로 원본 파일을 원자적으로 교체합니다.
- 존재하지 않는 ID를 지정하면 오류 메시지와 힌트를 출력하고 종료 코드 `1`로 종료합니다.

### 거래 삭제 (`delete`)

```bash
python -m budget_app delete --id TX-000001
```

### CSV 가져오기 / 내보내기 (`import` / `export`)

```bash
# 내보내기 (--month 또는 --from/--to 중 하나 이상 필수)
python -m budget_app export --out export.csv --month 2024-01
python -m budget_app export --out range.csv --from 2024-01-01 --to 2024-01-31

# 가져오기
python -m budget_app import --from import.csv
```

### 보너스 기능: 백업 (`backup`) 및 반복 내역 (`recurring`)

```bash
# 타임스탬프 백업 폴더 생성 (<data-dir>/backups/backup_YYYYMMDD_HHMMSS_...)
python -m budget_app backup

# 반복 내역 등록 / 조회 / 특정 월 일괄 반영 / 삭제
python -m budget_app recurring add --type expense --day 25 --category rent --amount 500000 --memo "월세"
python -m budget_app recurring list
python -m budget_app recurring apply --month 2024-02
python -m budget_app recurring remove --id REC-000001
```

---

## 5. `import` / `export` CSV 스키마

- **인코딩**: UTF-8 (가져오기 시 UTF-8 BOM `utf-8-sig` 자동 처리), **헤더 포함**
- **컬럼 순서**: `date,type,category,amount,memo,tags`

| column | required | 설명 |
| --- | --- | --- |
| `date` | Y | 거래 날짜 (`YYYY-MM-DD`) |
| `type` | Y | `income` 또는 `expense` |
| `category` | Y | 사전에 등록된 카테고리명 |
| `amount` | Y | 양수 정수 (예: `15000`) |
| `memo` | N | 메모 문자열 (없으면 빈 값) |
| `tags` | N | 쉼표(`,`)로 구분된 태그 문자열 (예: `"meal,lunch"`) |

---

## 6. 테스트 실행

```bash
python -m unittest discover -s tests -v
```
