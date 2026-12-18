"""
컴프야 리세 매크로 자동 업데이트 (GitHub 공개 저장소에서 받아오기)

저장소 구조 (main 브랜치 맨 위)
  version.json        {"version": "1.2.0", "notes": "바뀐 점"}
  compya_reroll.py, compya_gui.py, updater.py, *.bat, templates/flow/...

업데이트할 때
  - 지금 파일들을 backup/버전_날짜시간/ 에 먼저 복사해 둠
  - config.json, tuning.json, results/, shots/, backup/ 은 절대 건드리지 않음
"""

import datetime
import io
import json
import os
import shutil
import urllib.request
import zipfile

KEEP_FILES = {"config.json", "tuning.json", "progress.json"}
KEEP_DIRS = {"results", "shots", "backup", "dist", "build", "__pycache__"}
UA = {"User-Agent": "compya-reroll-updater"}


def _get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_version(v):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("vV").split("."))
    except ValueError:
        return (0,)


def is_newer(remote, local):
    return parse_version(remote) > parse_version(local)


def clean_repo(repo):
    """'https://github.com/abc/compya-reroll' 같은 주소도 'abc/compya-reroll' 로"""
    repo = repo.strip().rstrip("/")
    if "github.com/" in repo:
        repo = repo.split("github.com/", 1)[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    parts = [p for p in repo.split("/") if p]
    if len(parts) < 2:
        raise ValueError("저장소는 '아이디/저장소이름' 형식으로 적어 주세요. 예: kim123/compya-reroll")
    return f"{parts[0]}/{parts[1]}"


def remote_info(repo, branch="main"):
    """원격 version.json 읽기. API(바로 반영)를 먼저, 안 되면 raw 주소."""
    repo = clean_repo(repo)
    try:
        data = _get(f"https://api.github.com/repos/{repo}/contents/version.json?ref={branch}",
                    headers={"Accept": "application/vnd.github.raw+json"})
    except Exception:
        data = _get(f"https://raw.githubusercontent.com/{repo}/{branch}/version.json")
    info = json.loads(data.decode("utf-8-sig"))
    if "version" not in info:
        raise ValueError("version.json 에 version 이 없어요.")
    return info


def _program_files(base):
    for root, dirs, files in os.walk(base):
        rel_root = os.path.relpath(root, base)
        top = rel_root.split(os.sep)[0]
        if rel_root != "." and top in KEEP_DIRS:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not (rel_root == "." and d in KEEP_DIRS) and not d.startswith(".")]
        for f in files:
            rel = os.path.normpath(os.path.join(rel_root, f))
            if rel in KEEP_FILES:
                continue
            yield rel


def install(repo, base, current_version, branch="main", log=print):
    """새 버전을 내려받아 덮어쓰기. 성공하면 백업 폴더 경로를 돌려준다."""
    repo = clean_repo(repo)
    log("새 버전 내려받는 중...")
    data = _get(f"https://codeload.github.com/{repo}/zip/refs/heads/{branch}", timeout=90)
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = [n for n in zf.namelist() if not n.endswith("/")]
    if not names:
        raise ValueError("받은 파일이 비어 있어요.")
    root = names[0].split("/")[0] + "/"
    rels = {n[len(root):]: n for n in names if n.startswith(root)}
    for need in ("compya_reroll.py", "compya_gui.py", "version.json"):
        if need not in rels:
            raise ValueError(f"받은 파일에 {need} 가 없어요. 저장소를 확인해 주세요.")

    # 1) 지금 파일 백업
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bdir = os.path.join(base, "backup", f"{current_version}_{stamp}")
    for rel in _program_files(base):
        dst = os.path.join(bdir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(base, rel), dst)
    log(f"지금 버전은 {os.path.relpath(bdir, base)} 에 백업했어요.")

    # 2) 새 파일 덮어쓰기 (설정/결과 폴더는 건너뜀, 이상한 경로는 무시)
    count = 0
    for rel, member in rels.items():
        norm = os.path.normpath(rel)
        top = norm.split(os.sep)[0]
        if norm.startswith("..") or os.path.isabs(norm) or top in KEEP_DIRS or norm in KEEP_FILES \
                or top.startswith(".") or norm.lower() in ("readme.md", "license"):
            continue
        dst = os.path.join(base, norm)
        os.makedirs(os.path.dirname(dst) or base, exist_ok=True)
        with zf.open(member) as src, open(dst, "wb") as out:
            out.write(src.read())
        count += 1
    log(f"파일 {count}개를 새 버전으로 바꿨어요.")
    return bdir
