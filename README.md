# 나만의 용돈 기입장 (`budget_app`)

Python 표준 라이브러리만으로 구현한 파일 기반 콘솔 가계부 CLI 애플리케이션입니다.  
제너레이터(`yield`) 기반 스트리밍 처리, 데코레이터를 활용한 공통 관심사 분리, 엄격한 타입 힌트, 임시 파일 + `os.replace()` 기반 원자적 저장을 적용해 예외 상황에서도 데이터가 안전한 유지보수 가능한 구조로 설계했습니다.

---

## 1. 실행 환경 및 전체 명령 요약

- **권장 Python 버전**: Python 3.10 이상 (Python 3.9 환경에서도 호환)
- **의존성**: 외부 패키지 없이 **Python 표준 라이브러리만 사용** (`dataclasses`, `json`, `csv`, `argparse`, `heapq`, `tempfile`, `logging`, `unicodedata`, `calendar`, `pathlib` 등)

### 전체 기능 명령 요약표

| 기능 | 명령어 | 입력/옵션 | 핵심 동작 |
| --- | --- | --- | --- |
| 거래 추가 | `add` | 대화형 입력(날짜, 타입, 카테고리, 금액, 메모, 태그) | 입력 검증 후 `TX-XXXXXX` ID 발급 및 append 저장 |
| 거래 목록 | `list` | `[--limit N]` (기본 20) | 스트리밍 + `heapq.nlargest`로 최신순 N건 출력 |
| 거래 검색 | `search` | `[--from] [--to] [--category] [--type] [--q] [--tag] [--limit]` | `yield` 필터 파이프라인 기반 최신순 검색 |
| 월별 요약 | `summary` | `--month YYYY-MM [--top N]` (기본 5) | 단일 패스 스트리밍 집계, 예산 사용률·초과 경고, TOP N |
| 예산 관리 | `budget set\|show\|list` | `set --month YYYY-MM --amount 금액` | 월별 예산 upsert 저장 및 조회 |
| 카테고리 관리 | `category add\|list\|remove` | `[이름]` / `[--name]` / `[--replace-with]` | 카테고리 추가·조회·삭제(사용 중 차단/대체 이관) |
| 거래 수정 | `update` | `--id <id> [--date] [--type] [--category] [--amount] [--memo] [--tags]` | **옵션 기반 고정**, 임시 파일 후 원자적 교체 |
| 거래 삭제 | `delete` | `--id <id>` | ID 검증 후 임시 파일 + `os.replace()` 원자적 삭제 |
| 가져오기 | `import` | `--from <csv>` | UTF-8 CSV 검증 후 유효 행 일괄 반영(부분 성공) |
| 내보내기 | `export` | `--out <csv> (--month YYYY-MM \| --from ... --to ...)` | 필터 결과를 UTF-8 CSV로 스트리밍 저장 |
| 백업 (보너스) | `backup` | `[--out-dir <경로>]` | 타임스탬프 백업 폴더에 모든 데이터 파일 복사 |
| 반복 내역 (보너스) | `recurring add\|list\|apply\|remove` | `--type --day --category --amount` / `--month` | 매월 반복 규칙 등록 및 지정 월 자동 생성 |

---

## 2. 실행 방법 및 종료 코드 규약

프로젝트 루트 디렉토리에서 모듈 형태로 실행합니다.

```bash
python -m budget_app <command> [options]
```

- **도움말 확인**: 모든 명령과 서브커맨드는 `-help`, `--help`, `-h`를 지원합니다.
  ```bash
  python -m budget_app -help
  python -m budget_app summary -help
  python -m budget_app budget set -help
  ```
- **옵션 표기 통일**: `normalize_argv()`(`budget_app/cli.py`)가 단일 대시(`-limit`, `-from`, `-to`, `-month`, `-help`, `-data-dir`)와 이중 대시(`--limit`, `--from` 등)를 모두 정규화해 동일하게 처리합니다. `--data-dir`은 명령 앞뒤 어디에나 지정할 수 있습니다.
- **오류 출력 원칙**: 스택트레이스를 노출하지 않고 표준 오류(`stderr`)로 `[오류] <원인>`과 `[힌트] <해결 방법>`을 출력합니다.

### 종료 코드(Exit Code) 매핑 표

| 종료 코드 | 발생 조건 | 처리 위치 | 출력 형태 |
| --- | --- | --- | --- |
| `0` | 정상 실행 완료 및 `-help`/`--help` 출력 | `run_cli()` / `_cmd_*` | 정상 결과 메시지 (`stdout`) |
| `1` | 입력 검증 실패(`ValidationError`), 미존재 ID/파일(`NotFoundError`), 사용 중 카테고리 삭제 충돌(`ConflictError`), 저장소 I/O 오류(`StorageError`), `EOFError`, 예기치 않은 예외 | `@handle_cli_errors` (`budget_app/decorators.py`) | `[오류]` + `[힌트]` (`stderr`) |
| `2` | 잘못된 CLI 옵션, 알 수 없는 명령어, 필수 인자 누락 | `BudgetArgumentParser.error()` (`budget_app/cli.py`) | `[오류]` + `[힌트]` (`stderr`) |
| `130` | 실행 중 사용자 중단 (`Ctrl+C` / `KeyboardInterrupt`) | `@handle_cli_errors` (`budget_app/decorators.py`) | 중단 안내 `[오류]` + `[힌트]` (`stderr`) |

---

## 3. 모듈 아키텍처와 클래스 책임 경계

### 모듈 구조 및 호출 관계

```mermaid
flowchart TD
    Entry["__main__.py / cli.py (인자 정규화·파싱·대화형 입력)"] --> Decorators["decorators.py (에러 처리·로깅·시간 측정)"]
    Entry --> Formatter["formatter.py (Unicode 폭 정렬·리포트 포맷팅)"]
    Entry --> Service["service.py (BudgetService·filter_transactions)"]
    Service --> Models["models.py (데이터클래스·불변식 검증)"]
    Service --> Storage["storage.py (StorageManager·Repository·yield 스트리밍·원자적 교체)"]
    Service --> Exceptions["exceptions.py (BudgetAppError 계층)"]
    Storage --> Models
    Storage --> Exceptions
    Storage --> Disk["JSONL 영구 저장소 (./data/*.jsonl) 및 CSV 입출력"]
```

### 클래스별 역할, 책임 경계 및 분리 이유

| 계층 | 클래스 | 담당 책임 (What it does) | 책임 경계 (What it does NOT do) | 분리 이유 |
| --- | --- | --- | --- | --- |
| 모델 (`models.py`) | `Transaction`, `Category`, `Budget`, `RecurringRule`, `MonthlySummary` | 도메인 데이터 구조 정의, `__post_init__` 불변식 검증, `to_dict`/`from_dict` 직렬화 | 파일 I/O, 카테고리 등록 여부 조회, CLI 출력 금지 | 데이터 계약과 정합성 규칙을 한곳에 고정해 직렬화/검증 중복을 제거하기 위함 |
| 예외 (`exceptions.py`) | `BudgetAppError`, `ValidationError`, `NotFoundError`, `ConflictError`, `StorageError` | 오류 메시지(`message`), 복구 힌트(`hint`), 종료 코드(`exit_code`) 캡슐화 | 직접 출력(`print`)하거나 프로세스 종료(`sys.exit`)하지 않음 | 도메인/저장소 계층이 `stderr`에 결합되지 않고 예외만 던지면 CLI 데코레이터가 일관되게 처리하도록 분리 |
| 저장소 (`storage.py`) | `TransactionRepository`, `CategoryRepository`, `BudgetRepository`, `RecurringRepository`, `StorageManager` | 파일 경로 관리, 초기화(`ensure_initialized`), `yield` 스트리밍 읽기(`iter_jsonl`), 원자적 쓰기(`atomic_transform_jsonl`), 백업 | 비즈니스 규칙 판단(예: 카테고리 사용 중 삭제 차단 정책, 예산 사용률 계산) 금지 | 저장 포맷(JSONL)이나 엔진(향후 SQLite 등)을 교체해도 서비스 로직이 영향을 받지 않도록 영속성 캡슐화 |
| 서비스 (`service.py`) | `BudgetService` | 카테고리 존재 검증, 사용 중 카테고리 이관·삭제, 스트리밍 검색/월별 집계, 예산 초과 판정, CSV import/export, 반복 규칙 적용 | `input()`/`print()` 콘솔 UI, `argparse` 파싱, JSON 직렬화 직접 수행 금지 | CLI가 아닌 단위 테스트나 웹/API 등 다른 인터페이스에서도 동일 로직을 그대로 재사용할 수 있도록 분리 |
| CLI (`cli.py`) | `BudgetArgumentParser` | 단일/이중 대시 인자 파싱 및 오류 메시지 표준화 | 도메인 데이터 가공·저장 직접 수행 금지 | 인자 파싱 실패 시에도 파이썬 기본 영문 Usage 대신 일관된 `[오류]`/`[힌트]` 출력 보장 |

---

## 4. 저장 파일 위치, 초기 실행 및 JSONL vs CSV 선택 근거

### 저장 파일 구성

- **기본 폴더**: `./data` (`--data-dir <경로>` 또는 `-data-dir <경로>`로 변경 가능)
- **초기 실행 동작**: 데이터 폴더 또는 파일이 없으면 첫 실행 시 자동 생성하며 `[초기화]` 안내 메시지를 출력합니다. `categories.jsonl`이 처음 생성될 때는 기본 카테고리(`food`, `transport`, `rent`, `utilities`, `shopping`, `health`, `entertainment`, `salary`, `allowance`, `etc`)가 자동 등록됩니다. 만약 사용자가 모든 카테고리를 삭제해 목록이 비면, `add`/`import` 시 `category add`를 먼저 실행하도록 차단·안내합니다.

| 파일명 | 역할 | 저장 형식 예시 (JSONL 1줄) |
| --- | --- | --- |
| `transactions.jsonl` | 수입/지출 거래 내역 | `{"id": "TX-000001", "type": "expense", "date": "2024-01-15", "amount": 15000, "category": "food", "memo": "점심", "tags": ["meal"]}` |
| `categories.jsonl` | 등록된 카테고리 목록 | `{"name": "food"}` |
| `budgets.jsonl` | 월별 예산 설정 | `{"month": "2024-01", "amount": 500000}` |
| `recurring.jsonl` | 반복 거래 규칙 (보너스) | `{"id": "REC-000001", "type": "expense", "day": 25, "category": "rent", "amount": 500000, "memo": "월세", "tags": ["fixed"], "applied_months": ["2024-01"]}` |

*(실행 로그 및 성능 측정 기록은 같은 데이터 디렉토리의 `budget_app.log`에 저장됩니다.)*

### 프로그램 재실행 후 영구 유지 확인 예시

```bash
# 1차 실행: 초기화 및 거래 저장 후 프로그램 종료
$ python -m budget_app add
[초기화] 기본 저장 파일을 생성했습니다 (data): transactions.jsonl, budgets.jsonl, recurring.jsonl, categories.jsonl
날짜(YYYY-MM-DD): 2024-01-15
타입(income/expense): expense
카테고리: food
금액(양수): 15000
메모(선택): 점심
태그(쉼표로 구분, 없으면 엔터): meal
[저장 완료] id=TX-000001

# 2차 실행(새 프로세스 재시작): 저장된 JSONL 파일에서 데이터를 그대로 조회
$ python -m budget_app list --limit 5
ID        | 날짜       | 타입    | 카테고리 |     금액 | 메모 | 태그
----------+------------+---------+----------+----------+------+-----
TX-000001 | 2024-01-15 | expense | food     | 15,000원 | 점심 | meal
```

### 내부 저장 포맷 비교(JSONL vs CSV) 및 선택 근거

| 비교 항목 | JSONL (내부 영속 저장 채택) | CSV (외부 Import/Export 채택) |
| --- | --- | --- |
| 배열/중첩 타입 표현 | `tags: ["meal", "lunch"]` 리스트를 원본 타입 그대로 직렬화 | 단일 문자열 셀에 `"meal,lunch"`처럼 구분자 합치기·이스케이프 필요 |
| 줄 단위 스트리밍 (`yield`) | 1줄 = 완결된 1개 JSON 객체로 줄 단위 파싱·생성이 단순함 | 메모 내 줄바꿈·따옴표 이스케이프 처리 시 상태 추적 필요 |
| 단건 추가(Append) 안전성 | `append_jsonl()`로 파일 끝에 1줄만 추가하면 O(1) 완료 | 컬럼 순서/헤더 존재 여부를 매번 확인해야 함 |
| 스키마 확장성 | 선택 필드 추가 시 기존 JSONL 줄과 자연스럽게 하위 호환 | 기존 행의 컬럼 수 불일치 위험 발생 |
| 스프레드시트 호환성 | Excel 등에서 바로 열기 어려움 | Excel/Google Sheets 등에서 즉시 열람·편집 가능 |

**설계 결론**: 내부 영속 저장소(`transactions.jsonl` 등 4개 파일)는 타입 보존·O(1) 추가·안정적인 줄 단위 스트리밍을 위해 **JSONL**을 선택했고, 외부 데이터 교환(`import`/`export`)은 범용 호환성을 위해 **UTF-8 CSV**를 지원하는 이원화 구조로 설계했습니다.

---

## 5. 핵심 설계 원리: 스트리밍, 원자적 저장, 데코레이터, 타입 힌트

### 제너레이터(`yield`) 스트리밍과 메모리 절감 근거

일반적인 `json.load()` 또는 `readlines()` 방식은 파일 전체(`N`건)를 리스트로 적재해 `O(N)` 메모리를 점유합니다. 본 프로젝트는 아래 파이프라인으로 메모리 사용량을 최소화합니다.

1. `iter_jsonl(path)` → `TransactionRepository.iter_all()` (`budget_app/storage.py`): 파일을 `for line in fh:`로 한 줄씩 읽어 파싱한 뒤 `yield`로 1건씩 방출합니다 (**O(1) 메모리**).
2. `filter_transactions(stream, ...)` (`budget_app/service.py`): 입력 제너레이터를 순회하며 조건에 맞지 않는 레코드는 즉시 버리고 일치하는 레코드만 `yield`합니다.
3. 소비 단계별 최적화:
   - `list_transactions(limit=K)`: `heapq.nlargest(K, stream, key=...)`를 사용해 파일이 100만 건이어도 메모리에 최대 `K`개 객체만 유지합니다 (**O(K) 메모리**).
   - `summarize_month()`: 월 필터 스트림을 단일 패스(`for tx in monthly_stream:`)로 순회하며 합계와 카테고리별 누계 딕셔너리만 유지합니다 (**O(카테고리 수) 메모리**).
   - `export_csv()`: 필터 스트림에서 1건씩 꺼내 곧바로 `csv.writer.writerow()`로 임시 파일에 기록합니다 (**O(1) 메모리**).

### 원자적 저장·백업·충돌 처리 정책

- **원자적 교체 (`atomic_transform_jsonl`, `export_csv`)**: `update`, `delete`, `budget set`, `category remove`, `import`, `export` 등 기존 파일을 갱신할 때는 대상 파일과 같은 디렉토리에 `tempfile.NamedTemporaryFile(delete=False)`로 임시 파일을 만들고, 스트리밍 변환 기록 후 `flush()` + `os.fsync()`를 수행합니다. 읽기 스트림(`with path.open(...)`)을 완전히 닫은 뒤 `os.replace(tmp_path, path)`로 교체하므로 Windows 환경의 파일 잠금(`WinError 32`)을 방지하며, 중간에 예외가 발생해도 원본 파일은 손상되지 않고 `finally`에서 임시 파일을 정리합니다.
- **백업 (`StorageManager.create_backup`)**: `backup` 실행 시 타임스탬프 폴더(`<data-dir>/backups/backup_YYYYMMDD_HHMMSS_ffffff/`)에 4개 `.jsonl` 파일을 보존 복사(`shutil.copy2`)합니다.
- **충돌 처리 (`ConflictError`)**: 중복 카테고리 추가, 카테고리 목록이 비어 있을 때의 거래 추가/CSV 가져오기, 사용 중인 카테고리의 무단 삭제는 `ConflictError`(종료 코드 `1`)를 발생시켜 데이터 무결성을 보호합니다.

### 데코레이터 기반 공통 관심사 분리 (`budget_app/decorators.py`)

| 데코레이터 | 적용 위치 | 역할 |
| --- | --- | --- |
| `@handle_cli_errors` | `cli.py`의 `run_cli()` | `BudgetAppError`, `KeyboardInterrupt`, `EOFError`, `OSError`, 예기치 않은 `Exception`을 포착해 스택트레이스 없이 `[오류]`/`[힌트]` 출력 및 종료 코드 반환 |
| `@log_execution` | `service.py`의 CRUD·검색·요약·카테고리·예산·CSV·백업·반복 메서드 전체 | 실행 시작(`START`), 성공(`SUCCESS`), 실패(`FAIL`/`ERROR`)를 `budget_app.log`에 기록 (`--verbose` 또는 `BUDGET_APP_DEBUG=1` 시 `stderr` 출력) |
| `@measure_time` | `service.py`의 `add_transaction`, `list_transactions`, `search_transactions`, `update_transaction`, `delete_transaction`, `summarize_month`, `import_csv`, `export_csv`, `create_backup`, `apply_recurring_rules` | `time.perf_counter()`로 실행 시간(ms)을 측정해 `TIMING <함수명> elapsed=...ms` 로그 기록 (`BUDGET_APP_TIMING=1` 시 `stderr` 출력) |

로그 출력 예시 (`data/budget_app.log`):

```text
2026-12-18 02:50:11,102 [DEBUG] START summarize_month
2026-12-18 02:50:11,105 [INFO] TIMING summarize_month elapsed=2.84ms
2026-12-18 02:50:11,105 [DEBUG] SUCCESS summarize_month
```

### 타입 힌트의 이점과 적용 전/후 예시

모든 함수·메서드·데이터클래스에 `from __future__ import annotations`와 표준 `typing` 계약을 적용했습니다.

**Before (타입 힌트 미적용 시 모호한 계약)**:

```python
def filter_transactions(stream, month=None, date_from=None):
    # stream이 list인지 generator인지, 반환값이 즉시 평가 list인지 lazy iterator인지 알기 어렵고,
    # budget 조회 결과가 없을 때 None인지 빈 dict인지 호출부에서 실수하기 쉽다.
    ...

def get_budget(self, month):
    ...
```

**After (타입 힌트로 입출력 계약 명확화 — `budget_app/service.py`)**:

```python
def filter_transactions(
    stream: Iterator[Transaction],
    *,
    month: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    category: Optional[str] = None,
    tx_type: Optional[str] = None,
    query: Optional[str] = None,
    tag: Optional[str] = None,
) -> Iterator[Transaction]:
    ...

def get_budget(self, month: str) -> Optional[Budget]:
    ...
```

- **이점 1 (지연 평가 계약 보장)**: `Iterator[Transaction]` 입출력 명시를 통해 전체 리스트를 받지 않고 스트리밍 파이프라인을 유지해야 한다는 계약을 코드 수준에서 강제합니다.
- **이점 2 (`None` 안전성 및 정적 분석)**: `Optional[Budget]`, `Optional[float]` 명시를 통해 예산 미설정 월(`None`) 처리 누락을 IDE·정적 검사기(mypy/pyright) 단계에서 사전 차단합니다.
- **이점 3 (유지보수성과 자기 문서화)**: `MonthlySummary` 반환 계약을 통해 CLI 포맷터(`format_monthly_summary`)와 서비스 계층(`summarize_month`) 간 필드 타입 불일치를 예방합니다.

---

## 6. 주요 기능별 상세 사용법 및 정책

### 거래 추가 (`add` - 대화형)

```bash
python -m budget_app add
```

- 날짜(`YYYY-MM-DD`), 타입(`income`/`expense`), 등록된 카테고리, 양수 금액, 메모(선택), 태그(쉼표 구분, 선택)를 순차 입력받습니다.
- 잘못된 값을 입력하면 `[오류]` + `[힌트]`를 출력한 뒤 해당 항목만 다시 입력받으며, 파이프 입력이 즉시 종료(`EOF`)되면 스택트레이스 없이 종료 코드 `1`로 종료합니다.

### 거래 목록 (`list`) 및 검색 (`search`)

```bash
python -m budget_app list --limit 10
python -m budget_app search --from 2024-01-01 --to 2024-01-31 --type expense --category food --q 점심 --tag meal
```

- 정렬 기준은 `Transaction.sort_key = (date, parse_tx_numeric_id(id), id)` 내림차순(최신 날짜 우선, 같은 날은 최근 생성 ID 우선)입니다.
- `--from`이 `--to`보다 늦으면 `ValidationError`가 발생합니다.

### 예산 설정(`budget`) → 월별 요약(`summary`) 연동 및 초과 경고

1. **예산 저장**: `python -m budget_app budget set --month 2024-01 --amount 500000` 실행 시 `BudgetRepository.upsert()`가 `budgets.jsonl`에 월별 예산을 원자적으로 저장·갱신합니다. (`budget show --month YYYY-MM`, `budget list`로 조회 가능)
2. **요약 및 계산**: `python -m budget_app summary --month 2024-01 --top 3` 실행 시 `BudgetService.summarize_month()`가 해당 월 거래를 스트리밍 집계해 `총 수입`, `총 지출`, `잔액(총수입 - 총지출)`, 카테고리별 지출 합계 `TOP N`을 계산합니다.
3. **예산 사용률 및 초과 경고**: 해당 월 예산이 설정돼 있으면 `사용률(%) = (총 지출 / 예산 금액) * 100`을 함께 출력하며, `총 지출 > 예산 금액`이면 `[경고] 예산을 초과했습니다! (초과 금액: ...원)`을 표시합니다.
4. **거래가 없는 달**: 해당 월 거래 건수가 `0`건이면 `데이터 없음`을 명확히 출력합니다.

### 카테고리 관리(`category`) 삭제 및 대체 이동 정책

```bash
python -m budget_app category add                # 대화형 입력 (또는 category add coffee)
python -m budget_app category list
python -m budget_app category remove coffee
python -m budget_app category remove coffee --replace-with food
```

| 상황 | `--replace-with` 지정 여부 | 동작 및 결과 |
| --- | --- | --- |
| 사용 중인 거래/반복 내역 `0`건 | 미지정 또는 지정 | 대상 카테고리를 `categories.jsonl`에서 즉시 삭제 (종료 코드 `0`) |
| 사용 중인 내역 `1`건 이상 (CLI 인자로 이름 지정) | 미지정 | 데이터 참조 무결성을 위해 삭제 차단 (`ConflictError`, 종료 코드 `1`, `--replace-with` 안내 힌트 출력) |
| 사용 중인 내역 `1`건 이상 | `--replace-with <대체>` 지정 | `transactions.jsonl`과 `recurring.jsonl`의 해당 카테고리를 `<대체>`로 원자적 일괄 이관 후 기존 카테고리 삭제 |
| 사용 중인 내역 `1`건 이상 (대화형 `category remove`) | 미지정 | 사용 건수 안내 후 대체 카테고리 입력 유도 (엔터 시 취소/`ConflictError`) |

### 거래 수정 (`update` - 옵션 기반 고정) 및 삭제 (`delete`)

본 프로그램의 `update` 명령은 **옵션 기반 방식**으로 고정되어 있습니다.

```bash
python -m budget_app update --id TX-000001 --amount 18000 --memo "점심 회식" --tags "meal,team"
python -m budget_app delete --id TX-000001
```

- 수정 가능 옵션: `--date`, `--type`, `--category`, `--amount`, `--memo`, `--tags` (하나 이상 지정 필수; `--memo ""` / `--tags ""`로 비우기 가능)
- 존재하지 않는 ID를 전달하면 `NotFoundError`가 발생하며 스택트레이스 없이 종료 코드 `1`로 종료합니다.

### CSV `import` / `export` 스키마 및 부분 성공·복구 절차

```bash
python -m budget_app export --out export.csv --month 2024-01
python -m budget_app export --out range.csv --from 2024-01-01 --to 2024-01-31
python -m budget_app import --from import.csv
```

- **공통 규격**: UTF-8 인코딩(가져오기 시 `utf-8-sig`로 Excel UTF-8 BOM 자동 제거), 헤더 필수 포함.
- `export`는 `--month YYYY-MM` 또는 `--from`/`--to` 중 하나 이상의 조건이 필수이며, 두 종류의 기간 조건은 혼합할 수 없습니다.

| column | required | 설명 | 코드 처리 매핑 (`budget_app/service.py`) |
| --- | --- | --- | --- |
| `date` | Y | 거래 날짜 (`YYYY-MM-DD`) | Import: `Transaction(..., date=...)` → `validate_date()` / Export: `tx.date` (`CSV_COLUMNS[0]`) |
| `type` | Y | `income` 또는 `expense` | Import: `validate_transaction_type()` / Export: `tx.type` (`CSV_COLUMNS[1]`) |
| `category` | Y | 사전에 등록된 카테고리명 | Import: `registered_categories` 대조 검증 / Export: `tx.category` (`CSV_COLUMNS[2]`) |
| `amount` | Y | 양수 정수 (예: `15000`) | Import: `validate_positive_amount()` / Export: `tx.amount` (`CSV_COLUMNS[3]`) |
| `memo` | N | 메모 문자열 (생략/빈 값 허용) | Import: `str(row.get("memo") or "")` / Export: `tx.memo` (`CSV_COLUMNS[4]`) |
| `tags` | N | 쉼표(`,`) 구분 태그 문자열 | Import: `parse_tags()`로 리스트 변환 / Export: `",".join(tx.tags)` (`CSV_COLUMNS[5]`) |

#### `import` 부분 성공 정책 및 오류 복구 절차

`import_csv()`는 전체 롤백 대신 **부분 성공(Partial Success)** 전략을 따릅니다.
1. 파일 미존재·인코딩 오류·필수 헤더(`date,type,category,amount`) 누락 등 **구조적 오류**는 가져오기를 시작하기 전에 즉시 실패(종료 코드 `1`)합니다.
2. 개별 데이터 행의 날짜 형식 오류, 미등록 카테고리, 0/음수 금액 등은 `skipped_warnings`에 `[건너뜀] N행: <사유>`를 기록하고 건너뛴 뒤, 검증을 통과한 유효 행만 `append_batch_atomic()`으로 원자적 저장하고 `[완료] imported=X, skipped=Y`를 출력합니다.
3. **복구/재처리 절차**:
   - 대량 가져오기 전 `python -m budget_app backup`으로 사전 스냅샷을 확보해 두면 필요 시 `<data-dir>/backups/...`에서 즉시 복원할 수 있습니다.
   - `stderr`에 출력된 `[건너뜀] N행: ...` 메시지를 확인해 누락 카테고리를 `category add`로 추가하거나 원본 CSV의 해당 행만 별도 파일(`retry.csv`)로 분리·수정한 뒤 `python -m budget_app import --from retry.csv`로 재반영하면 중복 없이 미반영 건만 복구할 수 있습니다.

### 보너스 기능: 백업 (`backup`) 및 반복 내역 (`recurring`)

```bash
python -m budget_app backup
python -m budget_app recurring add --type expense --day 31 --category rent --amount 500000 --memo "월세" --tags fixed
python -m budget_app recurring list
python -m budget_app recurring apply --month 2024-02   # 2월 말일(28일/29일)로 자동 보정, 중복 적용 방지
python -m budget_app recurring remove --id REC-000001
```

---

## 7. 대량 데이터(10만 건 이상) 확장 시 병목 분석 및 개선 방안

현재 구조는 `yield` 스트리밍과 `heapq.nlargest` 덕분에 조회 시 메모리 사용량을 낮게 유지하지만, **10만 건 이상**으로 데이터가 커지면 다음 디스크 I/O 및 순차 스캔 병목이 나타납니다.

| 영역 | 10만 건 기준 현재 병목 지점 | 원인 | 개선 방안 |
| --- | --- | --- | --- |
| 단건 수정/삭제 (`update`, `delete`, `category remove --replace-with`) | 매 실행마다 `O(N)` 전체 파일 읽기 및 임시 파일 전체 재작성 발생 | JSONL은 가변 길이 텍스트 행이므로 특정 행만 제자리(in-place) 수정할 수 없음 | ① 표준 라이브러리 `sqlite3`로 이관해 B-Tree 인덱스 기반 `O(log N)` 갱신 수행, 또는 ② Append-only **Tombstone/Delta 로그** 기록 후 야간/임계치 도달 시 Compaction 실행 |
| ID 채번(`next_id_sequence`) 및 단건 조회(`find_by_id`) | 거래 추가(`add`)나 ID 조회 시 매번 파일 처음부터 끝까지 순차 스캔(`O(N)`) | 별도 시퀀스 상태 파일이나 ID 위치 인덱스가 없음 | ① 마지막 ID 시퀀스를 별도 메타 파일 또는 파일 끝(tail) 역순 읽기로 `O(1)` 획득, ② `id -> byte_offset` 보조 인덱스 파일 유지 |
| 조건 검색(`search`) 및 월별 집계(`summary`) | 매번 전체 `transactions.jsonl`을 처음부터 스캔하며, `--limit` 미지정 `search` 결과가 수만 건일 때 `sorted()`가 매칭 객체를 모두 메모리에 적재 | 단일 파일 저장 및 기본 정렬 상한 부재 | ① 월별/연도별 파일 파티셔닝(`transactions_2024-01.jsonl`)으로 `summary`/`search` 스캔 범위를 해당 월로 축소, ② `search`에 기본 `--limit`/커서 페이지네이션 도입, ③ 파일 끝부터 청크 단위로 읽는 역순 리더(reverse chunk reader) 적용 |
| 대량 가져오기(`import_csv`) | `append_batch_atomic()`이 기존 10만 건 파일을 매번 임시 파일로 복사한 뒤 신규 행을 병합 | 기존 내용과 신규 배치를 한 파일에서 원자적 교체 | 배치 적재 전 `backup` 생성 후 검증된 청크를 월별 파티션 파일에 분산 append하거나 SQLite 트랜잭션(`executemany`)으로 일괄 커밋 |

---

## 8. 테스트 실행

단위 테스트와 실제 `subprocess` 기반 CLI 종단 간(E2E) 테스트를 표준 라이브러리 `unittest`로 제공합니다.

```bash
python -m unittest discover -s tests -v
```
