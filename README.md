# 🖼️ K-See Studio

**초경량 무광고 고성능 이미지 뷰어 & 인쇄 스튜디오**  
*PyQt6 & ImageMagick & Win32 GDI 기반 고성능 윈도우 이미지 데스크톱 애플리케이션*

---

## ✨ 핵심 기능

- **초경량 무광고 & 즉시 구동**:
  - 광고 및 불필요한 백그라운드 프로세스가 없는 완전 순수 경량 뷰어
  - 23KB 독립 네이티브 런처 (`KSeeStudio.exe`) 제공
  - 더블클릭 시 0.1초 수준의 즉각적인 창 표시
- **단일 뷰 ↔ 바둑판 그리드 탐색**:
  - `Enter` 키 원클릭으로 대형 단일 이미지 보기와 썸네일 그리드 브라우징 즉시 전환
  - 좌측 폴더 탐색기 날개 바를 통한 빠른 탐색
  - 마우스 휠 줌, 마우스 드래그 팬(Pan), 마우스 영역 선택 크롭(Crop) 지원
- **N-Up 다중 선택 인쇄 & 실시간 미리보기**:
  - 1장, 2장, 4장, 6장, 8장 등 N-Up 레이아웃 지원
  - Win32 네이티브 프린터 드라이버 대화상자 직접 연동 및 용지 방향/여백 자동 계산
- **ImageMagick 7종 원클릭 일괄 변환 도구**:
  - 일괄 크기 조절 (Batch Resize), 포맷 변환 (PNG, JPG, WebP 등), 무손실 회전, 자르기 등 통합
- **윈도우 완벽 호환**:
  - 다크 / 라이트 테마 지원
  - 이미지 확장자 연결 프로그램 원클릭 등록 (`register_ksee_default.bat`)
  - 작업 표시줄 및 바탕화면 바로가기 생성기 포함

---

## 🚀 빠른 시작 (Quick Start)

### 1. 요구 사항
- Python 3.10 이상
- Windows 10 / 11

### 2. 필수 라이브러리 설치
```bash
pip install PyQt6
```
*(선택 사항: 고급 일괄 이미지 프로세싱을 위해 ImageMagick 설치 권장)*

### 3. 실행 방법
- **더블클릭 실행**: `run_ksee_studio.bat` 또는 `KSeeStudio.exe` 실행
- **터미널 실행**:
```bash
python ksee_studio.py
```

---

## 🛠 기본 프로그램(연결 프로그램) 등록

JPG, PNG 등 이미지 파일을 열 때 K-See Studio가 바로 열리도록 설정하려면:
- `register_ksee_default.bat`을 실행하거나,
- 터미널에서 `python register_associations.py`를 실행하세요.

---

## 📂 파일 구성

- `ksee_studio.py`: 단일 파일 완결형 메인 애플리케이션 소스코드 (5,655줄)
- `KSeeStudio.exe`: 23KB 윈도우 연결용 독립 실행 런처
- `register_ksee_default.bat`: 윈도우 이미지 연결 프로그램 등록 스크립트
- `create_shortcut.bat`: 바로가기 생성기
- `HANDOFF_KSEE_STUDIO.md`: 상세 아키텍처 및 개발 인수인계 내역서

---

## 📄 라이선스

- **라이선스**: 본 프로젝트는 **GNU General Public License v3.0 (GPLv3)** 하에 배포됩니다. (PyQt6 의존성 준수)


