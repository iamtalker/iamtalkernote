"""PC 릴리스: 확인 → 전체 시험 → exe 빌드 → 실행 확인 → (--publish 일 때만) 태그·push·GitHub 릴리스.

    py -3 tools/release.py                          시험·빌드·실행 확인까지만(밖에 아무것도 올리지 않는다)
    py -3 tools/release.py --publish --notes n.md   위를 모두 통과하면 게시

버전(app/version.py)은 미리 올려 커밋해 둔다. 어느 단계든 실패하면 거기서 멈춘다.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP = {"test_sync_engine.py": "syncthing.exe 경로 인자가 있어야 돈다",
        "test_webview.py": "창을 띄워 WebView2 를 보며, 창이 가려지면 실패한다. 필요하면 따로 돌린다"}


def stop(msg):
    sys.exit("중단: " + msg)


def run(*cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def must(*cmd):
    r = run(*cmd)
    if r.returncode:
        stop(" ".join(cmd) + "\n" + (r.stderr or r.stdout)[-2000:])
    return r.stdout.strip()


def check_repo(tag):
    if must("git", "branch", "--show-current") != "main":
        stop("main 가지에서 실행하세요")
    if must("git", "status", "--porcelain", "--untracked-files=no"):
        stop("커밋하지 않은 변경이 있습니다")
    if must("git", "tag", "--list", tag):
        stop(tag + " 태그가 이미 있습니다(app/version.py 를 올리세요)")


def run_tests():
    failed = []
    env = {**os.environ, "PYTHONUTF8": "1"}
    for path in sorted(glob.glob(os.path.join(ROOT, "tools", "test_*.py"))):
        name = os.path.basename(path)
        if name in SKIP:
            print("건너뜀", name, "-", SKIP[name])
            continue
        try:
            r = run(sys.executable, path, env=env, timeout=300)
            bad = r.returncode != 0 or re.search(r"✘|^FAIL ", r.stdout, re.M)
            tail = (r.stdout + r.stderr)[-800:]
        except subprocess.TimeoutExpired:
            bad, tail = True, "300초 안에 끝나지 않음"
        print("실패" if bad else "통과", name, flush=True)
        if bad:
            failed.append((name, tail))
    if failed:
        for name, tail in failed:
            print("\n=== " + name + "\n" + tail)
        stop("시험 %d개 실패" % len(failed))


def smoke(exe):
    """임시 설정·임시 노트 폴더로 exe 를 켜서 12초 뒤에도 살아 있는지 본다"""
    tmp = tempfile.mkdtemp(prefix="iat-release-")
    cfg = os.path.join(tmp, "appdata", "iamtalkernote")
    os.makedirs(cfg)
    os.makedirs(os.path.join(tmp, "v"))
    with open(os.path.join(cfg, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"root": os.path.join(tmp, "v")}, f)
    p = subprocess.Popen([exe], env={**os.environ, "APPDATA": os.path.join(tmp, "appdata"), "IAT_NO_SINGLE": "1"})
    time.sleep(12)
    alive = p.poll() is None
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    if not alive:
        stop("exe 가 켜지자마자 꺼졌습니다")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--publish", action="store_true", help="태그·push·GitHub 릴리스까지")
    ap.add_argument("--notes", help="릴리스 설명 파일(--publish 에 필요)")
    a = ap.parse_args()
    if a.publish and not (a.notes and os.path.isfile(a.notes)):
        stop("--publish 에는 --notes 파일이 필요합니다")
    with open(os.path.join(ROOT, "app", "version.py"), encoding="utf-8") as f:
        version = re.search(r'VERSION = "([^"]+)"', f.read()).group(1)
    tag = "v" + version
    if a.publish:   # 오래 걸리는 단계 앞에서 먼저 걸러 낸다
        check_repo(tag)
    run_tests()
    exe = os.path.join(ROOT, "iamtalkernote.exe")
    started = time.time()
    must(sys.executable, os.path.join("tools", "build_exe.py"))
    if not os.path.isfile(exe) or os.path.getmtime(exe) < started - 5:   # 앱이 켜져 있으면 build_exe 는 .new.exe 로 둔다
        stop("iamtalkernote.exe 를 새로 쓰지 못했습니다. 켜져 있는 앱을 끄고 다시 하세요")
    smoke(exe)
    with open(exe, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    print("\n%s 준비 완료\nSHA-256 %s" % (tag, sha))
    if not a.publish:
        print("게시하지 않았습니다(--publish 없음)")
        return
    check_repo(tag)   # 시험이 도는 사이에 바뀌지 않았는지
    with open(a.notes, encoding="utf-8") as f:
        body = f.read().rstrip() + "\n\nSHA-256 (`iamtalkernote.exe`): `%s`\n" % sha
    notes = os.path.join(tempfile.mkdtemp(prefix="iat-notes-"), "notes.md")
    with open(notes, "w", encoding="utf-8") as f:
        f.write(body)
    must("git", "tag", tag)
    must("git", "push", "origin", "main", tag)
    print(must("gh", "release", "create", tag, exe, "--verify-tag", "--latest", "--title", "iamtalkernote " + tag, "--notes-file", notes))


if __name__ == "__main__":
    main()
