# 나만의 용돈 기입장 (`budget_app`)

Python 표준 라이브러리만으로 구현한 파일 기반 콘솔 가계부 CLI 애플리케이션입니다.  
제너레이터(`yield`) 기반 스트리밍 처리, **공통 검증·에러·로깅·성능 측정 데코레이터 분리**, 엄격한 타입 힌트, 임시 파일 + `os.replace()` 기반 원자적 저장을 적용해 예외 상황에서도 데이터가 안전한 유지보수 가능한 구조로 설계했습니다.

---

## 1. 실행 환경 및 전체 명령·입출력 요약

- **권장 Python 버전**: Python 3.10 이상 (Python 3.9 환경에서도 호환)
- **의존성**: 외부 패키지 없이 **Python 표준 라이브러리만 사용** (`dataclasses`, `inspect`, `functools`, `json`, `csv`, `argparse`, `heapq`, `tempfile`, `logging`, `unicodedata`, `calendar`, `pathlib`)

### 기능별 명령 및 입출력 한눈에 보기

| 기능 | 명령 예시 | 입력 요약 | 출력 요약 |
| --- | --- | --- | --- |
| 거래 추가 | `python -m budget_app add` | 대화형(날짜·타입·카테고리·금액·메모·태그) | `[저장 완료] id=TX-000001` |
| 거래 목록 | `python -m budget_app list --limit 3` | `--limit N` (기본 20) | 최신순 정렬 테이블 (`ID \| 날짜 \| ...`) |
| 거래 검색 | `python -m budget_app search --from 2024-01-01 --q 점심` | `--from/--to/--category/--type/--q/--tag` | 조건 일치 내역 최신순 테이블 |
| 월별 요약 | `python -m budget_app summary --month 2024-01 --top 3` | `--month YYYY-MM [--top N]` | 총수입/총지출/잔액, 예산 사용률·경고, TOP N (없으면 `데이터 없음`) |
| 예산 관리 | `python -m budget_app budget set --month 2024-01 --amount 500000` | `set\|show\|list` | `[저장 완료] 2024-01 예산 500,000원` |
| 카테고리 | `python -m budget_app category add coffee` | `add\|list\|remove [--replace-with]` | `[저장 완료]`, 목록 또는 이관/삭제 결과 |
| 거래 수정 | `python -m budget_app update --id TX-000001 --amount 18000` | **옵션 기반 고정** (`--id` + 변경 필드) | `[수정 완료] id=TX-000001` |
| 거래 삭제 | `python -m budget_app delete --id TX-000001` | `--id <id>` | `[삭제 완료] id=TX-000001` |
| 가져오기 | `python -m budget_app import --from import.csv` | `--from <csv>` | `[완료] imported=5, skipped=0` |
| 내보내기 | `python -m budget_app export --out out.csv --month 2024-01` | `--out <csv>` + `--month` 또는 `--from/--to` | `[완료] out.csv (12 records)` |
| 백업 (보너스) | `python -m budget_app backup` | `[--out-dir <경로>]` | `[백업 완료] <backup_dir>` |
| 반복 (보너스) | `python -m budget_app recurring apply --month 2024-02` | `add\|list\|apply\|remove` | `[완료] 2024-02 반복 내역 반영: created=1` |

---

## 2. 실행 방법, 오류 예시 및 종료 코드 규약

```bash
python -m budget_app <command> [options]
```

- **도움말**: 모든 명령과 서브커맨드는 `-help`, `--help`, `-h`를 지원합니다 (`python -m budget_app -help`, `python -m budget_app summary -help`).
- **옵션 표기 통일**: `normalize_argv()`(`budget_app/cli.py`)가 `-limit`, `-from`, `-to`, `-month`, `-help`, `-data-dir` 등 단일 대시(`-`)와 이중 대시(`--`) 옵션을 동일하게 정규화합니다. `--data-dir`은 명령 앞뒤 어디서나 지정할 수 있습니다.

### 명령별 오류 출력 예시 (스택트레이스 미출력)

```text
# add: 잘못된 날짜 입력
$ python -m budget_app add
날짜(YYYY-MM-DD): 2024-13-40
[오류] 날짜 형식이 올바르지 않습니다 (YYYY-MM-DD).
[힌트] 예: 2024-01-15

# delete / update: 존재하지 않는 거래 ID
$ python -m budget_app delete --id TX-999999
[오류] 없는 데이터입니다. 거래 ID를 찾을 수 없습니다: TX-999999
[힌트] 'python -m budget_app list' 명령으로 존재하는 거래 ID를 확인하세요.

# category remove: 사용 중인 카테고리 무단 삭제 차단
$ python -m budget_app category remove food
[오류] 카테고리 'food'은(는) 3건의 내역에서 사용 중이므로 삭제할 수 없습니다.
[힌트] --replace-with <대체카테고리> 옵션을 지정해 기존 내역을 이동한 후 삭제하세요.

# export: 기간 조건 누락
$ python -m budget_app export --out out.csv
[오류] 내보내기 조건이 지정되지 않았습니다.
[힌트] --month YYYY-MM 또는 --from YYYY-MM-DD --to YYYY-MM-DD 조건을 지정하세요.
```

### 종료 코드(Exit Code) 매핑 표

| 종료 코드 | 포함 예외 / 상황 | 처리 위치 | 출력 |
| --- | --- | --- | --- |
| `0` | 정상 완료, `-help`/`--help`/`-h` 도움말 출력 | `run_cli()` / `_cmd_*` | 정상 결과 (`stdout`) |
| `1` | `ValidationError`(입력/CSV 검증), `NotFoundError`(미존재 ID/파일), `ConflictError`(중복·사용 중 카테고리), `StorageError`(JSONL 손상/I/O), `EOFError`, `OSError`, 예기치 않은 `Exception` | `@handle_cli_errors` (`budget_app/decorators.py`) | `[오류]` + `[힌트]` (`stderr`) |
| `2` | 알 수 없는 명령어/플래그, 필수 인자 누락, 잘못된 정수 인자 | `BudgetArgumentParser.error()` (`budget_app/cli.py`) | `[오류]` + `[힌트]` (`stderr`) |
| `130` | 사용자 강제 중단 (`Ctrl+C` / `KeyboardInterrupt`) | `@handle_cli_errors` (`budget_app/decorators.py`) | 중단 `[오류]` + `[힌트]` (`stderr`) |

---

## 3. 모듈 아키텍처와 클래스 책임 경계

각 Python 모듈 상단 docstring에 자신의 계층 책임과 호출자/피호출자 관계를 명시해 계층 역전을 방지합니다.

```mermaid
flowchart TD
    Entry["__main__.py / cli.py (인자 정규화·파싱·대화형 입력)"] --> Decorators["decorators.py (에러·검증·로깅·타이밍 데코레이터)"]
    Entry --> Formatter["formatter.py (Unicode 폭 정렬·요약 포맷터)"]
    Entry --> Service["service.py (BudgetService·filter_transactions)"]
    Service --> Decorators
    Service --> Models["models.py (데이터클래스·필드 검증기)"]
    Service --> Storage["storage.py (StorageManager·Repository·yield 스트리밍)"]
    Service --> Exceptions["exceptions.py (BudgetAppError 계층)"]
    Storage --> Models
    Storage --> Exceptions
    Storage --> Disk["JSONL 영구 저장소 (./data/*.jsonl) 및 CSV 입출력"]
```

### 클래스별 역할, 책임 경계 및 분리 이유

| 계층 (모듈) | 클래스 | 담당 책임 (What it does) | 금지 경계 (What it does NOT do) | 분리 이유 |
| --- | --- | --- | --- | --- |
| 모델 (`models.py`) | `Transaction`, `Category`, `Budget`, `RecurringRule`, `MonthlySummary` | 도메인 스키마 정의, `__post_init__` 불변식 검증, `to_dict`/`from_dict` 직렬화 | 파일 I/O, 카테고리 저장소 조회, CLI 출력 금지 | 데이터 계약과 정합성 규칙을 단일 진실 원천(SSOT)으로 고정하기 위함 |
| 예외 (`exceptions.py`) | `BudgetAppError`, `ValidationError`, `NotFoundError`, `ConflictError`, `StorageError` | 오류 원인(`message`), 힌트(`hint`), 종료 코드(`exit_code`) 캡슐화 | 직접 `print()` 하거나 `sys.exit()` 호출 금지 | 도메인/저장소가 터미널에 결합되지 않고 예외만 던지면 데코레이터가 일괄 처리하도록 분리 |
| 저장소 (`storage.py`) | `TransactionRepository`, `CategoryRepository`, `BudgetRepository`, `RecurringRepository`, `StorageManager` | 초기화(`ensure_initialized`), `yield` 스트리밍(`iter_jsonl`), 원자적 교체(`atomic_transform_jsonl`), 백업 | 카테고리 사용 중 삭제 차단 정책, 예산 사용률 계산 등 비즈니스 판단 금지 | 향후 저장 엔진(JSONL → SQLite 등)을 교체해도 서비스 로직이 수정되지 않도록 격리 |
| 서비스 (`service.py`) | `BudgetService` | 카테고리 존재 검증, 사용 중 카테고리 이관·삭제, 스트리밍 검색/집계, 예산 초과 판정, CSV 입출력, 반복 반영 | `input()`/`print()` 콘솔 UI, `argparse` 파싱, JSON 파일 포맷 직접 처리 금지 | CLI뿐 아니라 단위 테스트·API·배치 스크립트에서도 동일 비즈니스 로직을 재사용하기 위함 |
| CLI (`cli.py`) | `BudgetArgumentParser` | 단일/이중 대시 인자 파싱, 대화형 재입력 루프, 포맷터 호출 | 데이터 검증 규칙 중복 구현, 파일 직접 읽기/쓰기 금지 | 사용자 인터페이스 관심사를 도메인에서 분리해 파싱 오류도 일관된 형식으로 출력 |

**책임 경계 준수 사례**:
- *왜 `Transaction` 모델이 직접 `categories.jsonl`을 열어 카테고리 존재 여부를 검사하지 않는가?* → 모델은 순수 인메모리 값 객체여야 단위 테스트에서 파일 시스템 없이 즉시 검증할 수 있기 때문입니다. 등록 여부는 `BudgetService.ensure_category_registered()`가 담당합니다.
- *왜 `TransactionRepository`가 카테고리 삭제 가능 여부를 스스로 판단하지 않는가?* → "사용 중인 카테고리는 삭제 차단 또는 대체 이관"은 영속 계층이 아니라 애플리케이션 정책이므로 `BudgetService.remove_category()`가 거래·반복 내역 저장소를 함께 조율합니다.

---

## 4. 초기화·영구 저장, 재실행 유지 및 JSONL vs CSV 선택 근거

### 초기화 대상 파일 및 재실행 후 영구 유지 예시

기본 저장 폴더는 `./data`(`--data-dir`로 변경 가능)이며, 첫 실행 시 아래 **4개 영구 저장 파일**이 없으면 자동 생성되고 기본 카테고리(`food`, `transport`, `rent`, `utilities`, `shopping`, `health`, `entertainment`, `salary`, `allowance`, `etc`)가 등록됩니다. (만약 모든 카테고리를 수동 삭제해 비어 있으면 `add`/`import`를 차단하고 `category add`를 안내합니다.)

| 파일명 | 역할 | JSONL 1줄 예시 |
| --- | --- | --- |
| `transactions.jsonl` | 수입/지출 거래 내역 | `{"id": "TX-000001", "type": "expense", "date": "2024-01-15", "amount": 15000, "category": "food", "memo": "점심", "tags": ["meal"]}` |
| `categories.jsonl` | 등록된 카테고리 목록 | `{"name": "food"}` |
| `budgets.jsonl` | 월별 예산 설정 | `{"month": "2024-01", "amount": 500000}` |
| `recurring.jsonl` | 반복 거래 규칙 (보너스) | `{"id": "REC-000001", "type": "expense", "day": 25, "category": "rent", "amount": 500000, "memo": "월세", "tags": ["fixed"], "applied_months": ["2024-01"]}` |

```bash
# [1차 실행] 자동 초기화 + 거래 저장 후 프로세스 종료
$ python -m budget_app add
[초기화] 기본 저장 파일을 생성했습니다 (data): transactions.jsonl, budgets.jsonl, recurring.jsonl, categories.jsonl
날짜(YYYY-MM-DD): 2024-01-15
타입(income/expense): expense
카테고리: food
금액(양수): 15000
메모(선택): 점심
태그(쉼표로 구분, 없으면 엔터): meal
[저장 완료] id=TX-000001

# [2차 실행 - 재시작] 새 프로세스에서 기존 데이터 영구 유지 확인
$ python -m budget_app list --limit 5
ID        | 날짜       | 타입    | 카테고리 |     금액 | 메모 | 태그
----------+------------+---------+----------+----------+------+-----
TX-000001 | 2024-01-15 | expense | food     | 15,000원 | 점심 | meal
```

### JSONL vs CSV 포맷 비교 및 선택 근거

| 비교 항목 | JSONL (내부 영속 저장 채택) | CSV (외부 Import/Export 채택) |
| --- | --- | --- |
| 리스트/중첩 타입 보존 | `tags: ["meal", "lunch"]` 배열 타입을 그대로 직렬화 | 단일 셀에 `"meal,lunch"` 문자열로 합치고 따옴표 이스케이프 필요 |
| 줄 단위 스트리밍(`yield`) | 1줄 = 독립 JSON 객체 1건이므로 한 줄씩 지연 파싱 용이 | 메모 내 개행/따옴표 포함 시 상태 기반 멀티라인 파싱 필요 |
| 단건 추가(Append) 비용 | `append_jsonl()`로 파일 끝 1줄만 추가(`O(1)`) | 헤더 일치 여부 및 컬럼 순서 검사 필요 |
| 스키마 확장성 | 선택 필드 추가 시 기존 줄과 자연스럽게 하위 호환 | 기존 행과 컬럼 개수 불일치 발생 위험 |
| 사용자/외부 도구 호환성 | 텍스트 에디터·스크립트 친화적 | Excel/Google Sheets에서 즉시 열어 편집·공유 가능 |

**사용자 관점 선택 근거**: 사용자가 가계부에서 `"meal,lunch"`처럼 복수 태그를 입력하고 쉼표가 섞인 메모(`"점심, 커피"`)를 기록할 때, 내부 저장을 **JSONL**로 두면 파싱 모호성 없이 `O(1)` append와 줄 단위 스트리밍을 보장합니다. 반대로 사용자가 연말 정산이나 엑셀 분석을 위해 내역을 공유·일괄 등록할 때는 **CSV**(`export`/`import`)가 가장 편리하므로, 내부 영속은 JSONL·외부 교환은 CSV로 역할을 분리했습니다.

---

## 5. 핵심 설계 원리: 데코레이터, 스트리밍, 원자적 저장, 타입 힌트

### 데코레이터 기반 공통 관심사 분리 (`budget_app/decorators.py`)

예외 처리·로깅·성능 측정뿐 아니라 **입력 검증 전처리까지 데코레이터로 분리**해 서비스 메서드의 중복 검증 코드를 제거했습니다.

| 데코레이터 | 역할 | 적용 대상 |
| --- | --- | --- |
| `@handle_cli_errors` | `BudgetAppError`, `KeyboardInterrupt`, `EOFError`, `OSError`, 일반 예외를 포착해 스택트레이스 없이 `[오류]`/`[힌트]` 출력 및 종료 코드 반환 | `cli.py`의 `run_cli()` |
| `@validate_args(**validators)` | `inspect.signature`로 인자를 바인딩하고 `None`이 아닌 파라미터를 대응 검증 함수(`validate_date`, `validate_month`, `validate_positive_amount`, `validate_tx_id`, `parse_tags` 등)로 사전 검증·정규화 | `BudgetService`의 `add_transaction`, `list_transactions`, `search_transactions`, `update_transaction`, `delete_transaction`, `summarize_month`, `set_budget`, `get_budget`, `add_category`, `get_category_usage_count`, `remove_category`, `export_csv`, `add_recurring_rule`, `remove_recurring_rule`, `apply_recurring_rules`, `ensure_category_registered` |
| `@validate_date_range(from_param, to_param)` | 시작일(`date_from`)과 종료일(`date_to`)이 모두 존재할 때 `date_from > date_to`이면 즉시 `ValidationError` 발생 | `BudgetService.search_transactions()`, `BudgetService.export_csv()` |
| `@log_execution` | `START` / `SUCCESS` / `FAIL` / `ERROR` 실행 이력을 `budget_app.log`에 기록 (`--verbose` 시 `stderr` 출력) | `BudgetService` 주요 메서드 전반 |
| `@measure_time` | `time.perf_counter()`로 처리 시간(ms)을 측정해 `TIMING` 로그 기록 (`BUDGET_APP_TIMING=1` 시 `stderr` 출력) | I/O·집계·검색·배치 서비스 메서드 |

적용 예시 (`budget_app/service.py`):

```python
@log_execution
@measure_time
@validate_args(
    month=validate_month,
    date_from=validate_date,
    date_to=validate_date,
)
@validate_date_range("date_from", "date_to")
def export_csv(self, out_path: Path | str, *, month: Optional[str] = None, ...) -> int:
    ...
```

### 제너레이터(`yield`) 스트리밍과 메모리 절감 수치

- `iter_jsonl()` → `TransactionRepository.iter_all()` → `filter_transactions()`가 `yield`로 레코드를 1건씩 전달합니다.
- **메모리 절감 수치 예시 (거래 100,000건, 1건당 평균 ~300 Bytes 가정)**:
  - 전체 파일 일괄 로드(`json.load` / `readlines`): 약 **30 MB+**의 JSON 문자열/객체 리스트를 한 번에 메모리에 상주 (`O(N)`).
  - 본 구현 스트리밍(`iter_all` / `export_csv`): 한 시점에 **1건(~300 B)** 만 처리 후 방출 (`O(1)`).
  - `list --limit 20`: `heapq.nlargest(20, stream, ...)`로 10만 건을 훑어도 힙에 최대 **20건(~6 KB)** 만 유지 (`O(K)`).
  - `summary --month YYYY-MM`: 월별 합계·카테고리 누계 딕셔너리만 유지 (`O(카테고리 수)`).

### `update`/`delete` 원자적 안전화·백업·충돌 처리 절차

```mermaid
flowchart LR
    Start["update / delete / category remove 요청"] --> Validate["@validate_args 사전 검증"]
    Validate --> Check{"대상 ID/카테고리 유효 및 충돌 여부"}
    Check -- "미존재 ID / 사용 중 카테고리" --> Err["NotFoundError / ConflictError 발생 (원본 무수정, 종료코드 1)"]
    Check -- "유효" --> Tmp["같은 폴더에 .tmp 임시 파일 생성 + 스트리밍 변환 기록"]
    Tmp --> Flush["flush() + os.fsync() 후 원본 읽기 핸들 종료"]
    Flush --> Replace["os.replace(tmp, target) 원자적 교체"]
```

- 읽기 스트림(`with path.open(...)`)을 완전히 닫은 뒤 `os.replace()`를 호출하므로 Windows 파일 잠금(`WinError 32`)을 방지하고, 중간 오류 시 `finally`에서 임시 파일을 정리해 원본 파일 손상을 막습니다.
- 작업 전 `python -m budget_app backup`으로 `<data-dir>/backups/backup_YYYYMMDD_HHMMSS_ffffff/` 스냅샷을 남길 수 있습니다.

### 타입 힌트의 이점과 적용 전/후 예시

#### 사례 1: 스트리밍 필터 및 선택적 반환 계약 (`budget_app/service.py`)

```python
# Before: stream이 list인지 generator인지, 반환값이 None일 수 있는지 호출부에서 알 수 없음
def filter_transactions(stream, month=None): ...
def get_budget(self, month): ...

# After: 지연 이터레이터 계약과 Optional 반환을 시그니처에 명시
def filter_transactions(
    stream: Iterator[Transaction],
    *,
    month: Optional[str] = None,
) -> Iterator[Transaction]: ...

def get_budget(self, month: str) -> Optional[Budget]: ...
```

#### 사례 2: 월별 요약 모델 반환 및 부분 수정 시그니처 (`budget_app/service.py`, `budget_app/models.py`)

```python
# Before: 딕셔너리 키 오타("total_expnse")나 문자열 금액 혼입을 실행 전까지 발견 불가
def summarize_month(self, month, top=5) -> dict: ...
def update_transaction(self, tx_id, amount=None, tags=None): ...

# After: 고정 데이터클래스와 명확한 입력 계약으로 IDE 자동완성·정적 분석(mypy/pyright) 지원
def summarize_month(self, month: str, top: int = 5) -> MonthlySummary: ...
def update_transaction(
    self,
    tx_id: str,
    *,
    amount: Any = None,
    tags: Any = None,
) -> Transaction: ...
```

---

## 6. 주요 기능 상세 흐름 및 CSV 스키마·복구 절차

### 예산 설정(`budget`) → 월별 요약(`summary`) 연동 예시

`budgets.jsonl`에 저장된 월 예산을 `summarize_month()`가 읽어 사용률(`총지출 / 예산 * 100`)과 초과 여부를 자동 계산합니다. 거래가 없는 달은 `데이터 없음`을 출력합니다.

```bash
$ python -m budget_app budget set --month 2024-01 --amount 500000
[저장 완료] 2024-01 예산 500,000원

$ python -m budget_app summary --month 2024-01 --top 3
[2024-01 월별 요약]
총 수입: 3,000,000원
총 지출: 570,000원
잔액: 2,430,000원
예산: 500,000원 (사용률 114.0%)
[경고] 예산을 초과했습니다! (초과 금액: 70,000원)

지출 TOP 3
1) rent 400,000원
2) food 120,000원
3) transport 50,000원

$ python -m budget_app summary --month 2025-12 --top 3
[2025-12 월별 요약]
데이터 없음
```

### 카테고리 삭제 차단 및 대체 이관 규칙

```bash
# 사용 중인 카테고리 삭제 차단 (종료 코드 1)
$ python -m budget_app category remove food
[오류] 카테고리 'food'은(는) 2건의 내역에서 사용 중이므로 삭제할 수 없습니다.
[힌트] --replace-with <대체카테고리> 옵션을 지정해 기존 내역을 이동한 후 삭제하세요.

# 대체 카테고리로 내역 일괄 이관 후 삭제 (종료 코드 0)
$ python -m budget_app category remove food --replace-with snack
[삭제 완료] category=food (기존 2건을 'snack'(으)로 이동)
```

| 사용 건수 (거래+반복) | `--replace-with` 지정 여부 | 처리 정책 |
| --- | --- | --- |
| `0`건 | 무관 | `categories.jsonl`에서 즉시 삭제 |
| `1`건 이상 (CLI 인자) | 미지정 | `ConflictError`로 삭제 차단 (무결성 보호) |
| `1`건 이상 | `--replace-with <대체>` | `transactions.jsonl`·`recurring.jsonl` 내역을 `<대체>`로 원자적 이관 후 삭제 |
| `1`건 이상 (대화형) | 미지정 | 대체 카테고리 입력 유도 (빈 입력 시 취소/`ConflictError`) |

### `import` / `export` CSV 헤더·스키마 및 부분 성공 재처리 체크리스트

- **공통 규격**: UTF-8 인코딩(가져오기 시 `utf-8-sig`로 Excel BOM 자동 제거), 헤더 필수 포함
- **고정 헤더 순서**: `date,type,category,amount,memo,tags` (`CSV_COLUMNS` in `budget_app/service.py`)

| column | required | 설명 | 읽기(`import_csv`) / 쓰기(`export_csv`) 코드 대응 |
| --- | --- | --- | --- |
| `date` | Y | 거래 날짜 (`YYYY-MM-DD`) | Import: `Transaction(..., date=...)` (`validate_date`) / Export: `tx.date` |
| `type` | Y | `income` 또는 `expense` | Import: `validate_transaction_type` / Export: `tx.type` |
| `category` | Y | 사전에 등록된 카테고리명 | Import: `registered_categories` 대조 검증 / Export: `tx.category` |
| `amount` | Y | 양수 정수 (예: `15000`) | Import: `validate_positive_amount` / Export: `tx.amount` |
| `memo` | N | 메모 문자열 (생략/빈 값 허용) | Import: `str(row.get("memo") or "")` / Export: `tx.memo` |
| `tags` | N | 쉼표(`,`) 구분 태그 문자열 | Import: `parse_tags()` / Export: `",".join(tx.tags)` |

**오류 행 재처리·복구 체크리스트 (`import` 부분 성공 전략)**:
- [ ] **1단계(사전 백업)**: 대량 가져오기 전 `python -m budget_app backup`으로 복원 지점 확보
- [ ] **2단계(오류 리포트 확인)**: `stderr`에 출력된 `[건너뜀] N행: <사유>`와 `[완료] imported=X, skipped=Y` 확인 (구조적 헤더/인코딩 오류는 반영 전 즉시 중단)
- [ ] **3단계(원인 해결)**: 미등록 카테고리 오류면 `category add` 실행, 형식 오류면 원본 CSV에서 건너뛴 행(`N행`)만 분리·수정한 `retry.csv` 작성
- [ ] **4단계(재반영)**: `python -m budget_app import --from retry.csv`로 이미 적재된 유효 건 중복 없이 누락분만 추가

---

## 7. 대량 데이터(10만 건 이상) 확장 시 병목 및 우선순위별 개선안

| 우선순위 | 영역 | 10만 건(~30MB) 기준 병목 | 개선 방안 및 기대 효과 |
| --- | --- | --- | --- |
| **P1 (최우선)** | 단건 수정/삭제 (`update`, `delete`, `category remove --replace-with`) | 매 요청마다 10만 건 전체 순차 스캔 + ~30MB 임시 파일 재작성(`O(N)` 디스크 I/O) | 표준 라이브러리 `sqlite3`로 이관해 B-Tree 인덱스 기반 `O(log N)` 갱신 수행, 또는 JSONL 유지 시 Append-only **Tombstone/Delta 로그 + 주기적 Compaction** 도입 |
| **P2 (높음)** | 검색(`search`)·월별 집계(`summary`) | 매번 전체 파일을 처음부터 순회하며, `--limit` 없는 `search`가 수만 건 매칭 시 `sorted()`로 전체 매칭 객체 적재 | **월별 파일 파티셔닝**(`transactions_2024-01.jsonl`)으로 스캔 범위를 1/12~1/36로 축소, `search` 기본 `--limit`/커서 페이지네이션 적용, 역순 청크 리더 도입 |
| **P3 (보통)** | ID 채번(`next_id_sequence`) 및 대량 `import` | `add` 시마다 마지막 ID를 찾기 위해 10만 행 순차 스캔(`O(N)`), `append_batch_atomic`이 기존 파일 전체 복사 병합 | 마지막 시퀀스 메타 파일 또는 파일 꼬리(tail) 역순 읽기로 `O(1)` 채번, 배치 적재 시 파티션별 분산 append 또는 `sqlite3.executemany()` 일괄 커밋 |

---

## 8. 테스트 실행

```bash
python -m unittest discover -s tests -v
```
