"""번호 목록이 사이에 낀 문단 때문에 나뉘어도 번호가 이어지는지 시험(전부 1 로 보이던 문제): py -3 -I -X utf8 tools/test_md_list_start.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
from wikiconv import markdown as md  # noqa: E402
import wikiconv  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails += 1


SRC = "1. 가\n\n글A\n\n2. 나\n\n글B\n\n3. 다\n\n- 점\n"
doc = md.read(SRC, "t")
lists = [b for b in doc.blocks if b[0] == "list"]
check("첫 목록은 번호 없이(1부터)", lists[0] == ["list", True, lists[0][2]])
check("둘째·셋째 목록은 시작 번호 2·3", [b[3] for b in lists[1:3]] == [2, 3])
check("글머리 목록에는 시작 번호가 붙지 않는다", len(lists[3]) == 3)
out = md.write(doc, "t", False)
check("마크다운으로 되쓰면 번호가 그대로", "\n2. 나" in out and "\n3. 다" in out)
check("되쓴 글을 다시 읽어도 같다", [b[3:] for b in md.read(out, "t").blocks if b[0] == "list"] == [b[3:] for b in lists])
html = wikiconv.render(doc, "html", "t")
check("HTML 은 start 속성", 'start="2"' in html and 'start="3"' in html)
plain = md.read("1. a\n2. b\n3. c\n", "t").blocks
check("이어진 목록은 그대로(시작 번호 없음)", plain == [["list", True, plain[0][2]]] and len(plain[0][2]) == 3)
sub = md.read("1. a\n   5. x\n   6. y\n2. b\n", "t").blocks
check("하위 목록의 시작 번호", sub[0][2][0][-1][3] == 5)

print("FAILS:", fails)
sys.exit(1 if fails else 0)
