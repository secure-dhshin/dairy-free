# 데어리 프리 큐레이션 사이트 자동화 패키지 (Cloudflare Pages + GitHub Actions)

실제 Google Sheet(`1ohAYRnF5P5j275RRZ3CrQpYkStszqYeH5uZRr1YQ5Z0`, `Products` 탭 `gid=1526809451`)의 스키마에 맞춰 구성된 **월 $0 정적 배포 키트**입니다.

## 1. 확인된 시트 구조 (요약)
- 전체 탭(8개): `Products`(43행·28열), `Settings`, `Guide`, `Restaurants`, `Locations`, `Menu Items`, `Menu History`, `Restaurant Posts`
- 주의: `Products` 탭은 **1~2행이 제목·설명, 3행이 빈 행, 4행이 실제 헤더**입니다. `scripts/sync_sheet.py`가 자동으로 헤더 행(4행)을 감지합니다.
- 상태 분포(`Queue status`): `Posted` 1건, `Needs review` 42건 (`Ready` 0건)
- 데이터 품질 참고:
  - 1번 행(`DF-20261104-DAIYA`)은 `Image URL`이 비어 있으나 `Product image URLs (one per line)`에 값이 있어 스크립트가 자동 폴백합니다.
  - `Retailer / purchase link`는 18/43건 비어 있어 상세 화면에서 `Product URL`을 기본 버튼으로 사용합니다.
  - `DF-20261104-DAIYA`의 `Editor notes`에 `Ghost API 405: Error: Request Blocked` 오류가 기록되어 있으며, 정적 빌드(Cloudflare Pages)로 전환하면 해당 API 차단을 완전히 피할 수 있습니다.
- `Settings` 탭의 `Daily post time (Asia/Seoul)`=`09:00`에 맞춰 Actions `cron`을 `'0 0 * * *'`(UTC 00:00 = KST 09:00)으로 설정했습니다.

## 2. 디렉터리 구성
- `.github/workflows/sync-and-deploy.yml`: 매일 KST 09:00 자동 동기화 + Cloudflare Pages 배포 워크플로
- `scripts/sync_sheet.py`: Python 표준 라이브러리 전용 CSV → JSON 변환·검증 스크립트 (설치 불필요)
- `site/index.html`, `site/styles.css`, `site/app.js`: 검색·카테고리 필터·교차접촉 필터·알레르기 고지·상세 모달을 갖춘 정적 카탈로그
- `site/data/products.json`: 동기화 결과 파일 (초기 프리뷰용 데이터 포함)

## 3. 사용자 직접 설정 항목 (필수)

### A. GitHub 저장소 생성 및 파일 업로드
1. GitHub에서 새 저장소 생성(공개 저장소는 Actions 무제한 무료, 비공개는 월 2,000분 무료)
2. 이 압축 패키지의 모든 파일을 저장소 루트에 푸시

### B. GitHub Secrets & Variables 등록
저장소 **Settings → Secrets and variables → Actions**에서 추가:

| 구분 | 이름 | 값 / 설명 |
| --- | --- | --- |
| Secret | `SHEET_CSV_URL` | `https://docs.google.com/spreadsheets/d/1ohAYRnF5P5j275RRZ3CrQpYkStszqYeH5uZRr1YQ5Z0/export?format=csv&gid=1526809451` |
| Secret | `CLOUDFLARE_API_TOKEN` | Cloudflare 대시보드 → API Tokens → `Cloudflare Pages: Edit` 권한 발급 |
| Secret | `CLOUDFLARE_ACCOUNT_ID` | Cloudflare 대시보드 우측 사이드바 Account ID |
| Variable | `CF_PAGES_PROJECT` | 생성한 Cloudflare Pages 프로젝트명 (기본값: `dairy-free-korea`) |
| Variable | `PUBLISHED_STATUSES` | 노출할 `Queue status` 목록 (예: `Posted,Ready` 또는 프리뷰용 `ALL`) |

### C. Cloudflare Pages 프로젝트 생성
1. Cloudflare 대시보드 → **Workers & Pages → Create → Pages → Direct Upload**로 빈 프로젝트 생성 (예: `dairy-free-korea`)
2. GitHub Actions 첫 실행(**Actions → Sync Google Sheet & Deploy → Run workflow**) 후 생성된 `*.pages.dev` 주소 확인
3. 커스텀 도메인이 필요하면 Pages 프로젝트의 **Custom domains**에 연결(무료 HTTPS)

## 4. 공개 CSV vs 비공개 서비스 계정 선택 기준
- **현재 권장(공개 CSV):** 시트가 '링크가 있는 모든 사용자 보기 가능'으로 유지된다면 추가 인증키 없이 `SHEET_CSV_URL`만으로 $0 운영이 가능합니다.
- **비공개 전환 시:** Google Cloud 무료 프로젝트에서 Sheets API 활성화 → 서비스 계정 생성 → 시트에 읽기 전용으로 공유 → `sync_sheet.py`를 `google-api-python-client` 또는 OAuth 토큰 방식으로 확장하세요.

## 5. 로컬 테스트 방법
```bash
# 공개 CSV로 테스트
python3 scripts/sync_sheet.py --out site/data/products.json --statuses ALL

# 정적 사이트 로컬 확인
python3 -m http.server 8000 -d site
# 브라우저에서 http://localhost:8000 열기
```
