"""가져온 폴더(노트 폴더 밖의 pdf·txt·mp3 …)를 읽어 검색 색인에 넣는다.

노트(.md)와는 따로 둔 문서 색인이다: 원본 파일은 그 자리에 두고(읽기만 한다), 글만 뽑아 DB 에 적어 둔다.
확장자마다 글을 뽑는 도구(EXTRACTORS)가 달라서, 새 형식은 함수 하나를 더하면 된다.
  - 글 파일(txt md csv …): 그대로 읽는다
  - pdf: pypdf (BSD-3-Clause)
  - docx pptx xlsx: zip 안의 xml 에서 글만 (표준 라이브러리)
  - mp3 flac m4a ogg wav …: 파일 이름 + ID3 등 태그 — tinytag (MIT)
"""
import hashlib
import json
import os
import shutil
import re
import sqlite3
import threading
import time
import zlib
import zipfile
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from xml.etree import ElementTree

import store as st

TEXT_EXT = ("txt", "md", "markdown", "csv", "tsv", "log", "json", "xml", "html", "htm", "ini", "yaml", "yml", "rtf")
OFFICE_EXT = ("docx", "pptx", "xlsx")
AUDIO_EXT = ("mp3", "flac", "m4a", "ogg", "wav", "wma", "opus")
DEFAULT_EXTS = ["pdf", "txt", "md", "mp3", "mp4"]
KNOWN_EXTS = ["pdf", *TEXT_EXT, *OFFICE_EXT, *AUDIO_EXT]
MAX_TEXT_BYTES = 30_000_000     # 이보다 큰 글 파일은 이름만 색인
MAX_PDF_BYTES = 300_000_000
MAX_OFFICE_PART = 60_000_000    # docx·pptx·xlsx 안에서 풀어 읽을 xml 한 개의 크기 상한
MAX_CHARS = 3_000_000          # 파일 하나에서 색인할 글자 수 상한
PDF_SECONDS = 120               # PDF 한 개를 읽는 데 쓸 시간 상한(넘으면 읽은 데까지만)
STUCK_SECONDS = PDF_SECONDS + 60   # 이 시간이 넘도록 끝나지 않는 파일은 멈춘 것으로 보고 그 작업 프로세스를 죽인다
HEAVY_EXT = ("pdf", *OFFICE_EXT)   # 오래 걸려서 다른 프로세스에서 나눠 읽는 형식
DOC_VERSION = 1


def _squash(text):
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _read_text(path, size):
    if size > MAX_TEXT_BYTES:
        return ""
    with open(path, "rb") as fh:
        text = st.decode(fh.read())
    return re.sub(r"<[^>]+>", " ", text) if path.lower().endswith((".html", ".htm", ".xml")) else text


def _read_pdf(path, size):
    if size > MAX_PDF_BYTES:
        return ""
    from pypdf import PdfReader
    reader = PdfReader(path, strict=False)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:  # noqa: BLE001
            return ""
    out, total, deadline = [], 0, time.time() + PDF_SECONDS
    for page in reader.pages:
        try:
            t = page.extract_text() or ""
        except Exception:  # noqa: BLE001  (깨진 쪽은 건너뛴다)
            continue
        out.append(t)
        total += len(t)
        if total > MAX_CHARS or time.time() > deadline:   # 너무 큰·느린 PDF 는 읽은 데까지만 색인
            break
    return "\n\n".join(out)


def _read_office(path, size):
    ext = path.lower().rsplit(".", 1)[-1]
    parts = {"docx": ("word/document.xml",), "pptx": None, "xlsx": ("xl/sharedStrings.xml",)}[ext]
    out = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if parts is None:   # pptx: 슬라이드 순서대로
            parts = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
        for name in parts:
            if name not in names or z.getinfo(name).file_size > MAX_OFFICE_PART:   # 압축 비율이 아주 큰 파일은 읽지 않는다
                continue
            root = ElementTree.fromstring(z.read(name))
            for el in root.iter():
                tag = el.tag.rsplit("}", 1)[-1]
                if tag in ("t",) and el.text:
                    out.append(el.text)
                elif tag in ("p", "si", "br"):
                    out.append("\n")
    return "".join(out)


def _read_audio(path, size):
    """소리는 글이 없으니 태그(제목·가수·앨범·연도·장르·가사·댓글)를 글로 만든다"""
    from tinytag import TinyTag
    tag = TinyTag.get(path)
    rows = [("제목", tag.title), ("가수", tag.artist), ("앨범", tag.album), ("앨범 가수", tag.albumartist), ("작곡", tag.composer),
            ("연도", tag.year), ("장르", tag.genre), ("트랙", tag.track), ("댓글", tag.comment)]
    extra = getattr(tag, "extra", None) or {}
    lyrics = extra.get("lyrics") or extra.get("lyrics-eng") or extra.get("unsynced_lyrics") or ""
    if isinstance(lyrics, list):
        lyrics = "\n".join(map(str, lyrics))
    text = "\n".join(f"{k}: {v}" for k, v in rows if v)
    if tag.duration:
        text += f"\n길이: {int(tag.duration // 60)}분 {int(tag.duration % 60)}초"
    return text + ("\n\n" + str(lyrics) if lyrics else "")


def extractor(ext):
    """확장자 → 글을 뽑는 함수(path, size) → str. 못 읽는 형식이면 None"""
    if ext == "pdf":
        return _read_pdf
    if ext in OFFICE_EXT:
        return _read_office
    if ext in AUDIO_EXT:
        return _read_audio
    if ext in TEXT_EXT:
        return _read_text
    return None


def available():
    """쓸 수 있는 읽기 도구(없는 라이브러리는 빼고) → {확장자: 설명}"""
    info = {e: "글 파일" for e in TEXT_EXT}
    info.update({e: "Office 문서" for e in OFFICE_EXT})
    try:
        import pypdf  # noqa: F401
        info["pdf"] = "PDF (pypdf)"
    except ImportError:
        pass
    try:
        import tinytag  # noqa: F401
        info.update({e: "소리 태그 (tinytag)" for e in AUDIO_EXT})
    except ImportError:
        pass
    return info


def extract(path, ext, size):
    """파일 하나의 검색용 글. 읽다가 실패해도 이름은 색인되도록 빈 글을 돌려준다"""
    fn = extractor(ext)
    if not fn:
        return ""
    try:
        return _squash(fn(path, size))[:MAX_CHARS]
    except Exception:  # noqa: BLE001  (깨진 pdf 등)
        return ""


def extract_job(path, ext, size):
    """작업 프로세스에서 도는 함수(최상위여야 다른 프로세스가 부를 수 있다)"""
    return extract(path, ext, size)


def _kill(pool):
    for proc in list((getattr(pool, "_processes", None) or {}).values()):
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    pool.shutdown(wait=False, cancel_futures=True)


def heavy_results(jobs, cancelled=None, name_of=None, progress=None):
    """[(경로, 확장자, 크기)] 를 여러 프로세스로 나눠 읽으며 끝나는 대로 (경로, 글) 을 낸다.
    한 파일이 PDF_SECONDS+60 초가 넘게 멈춰 있으면 그 작업 프로세스를 죽이고 그 파일은 이름만 색인한 뒤 나머지를 이어서 읽는다.
    프로세스를 못 만드는 환경이면 같은 프로세스에서 하나씩 읽는다."""
    todo = list(jobs)
    workers = max(1, min(4, (os.cpu_count() or 2) - 1))
    while todo:
        if cancelled and cancelled():
            return
        try:
            pool = ProcessPoolExecutor(max_workers=workers)
            futs = {pool.submit(extract_job, p, ext, size): (p, ext, size) for p, ext, size in todo}
        except Exception:  # noqa: BLE001  (프로세스를 못 만드는 환경)
            for p, ext, size in todo:
                if cancelled and cancelled():
                    return
                if progress and name_of:
                    progress(name_of(p))
                yield p, extract(p, ext, size)
            return
        finished, started, stuck = set(), {}, None
        pending = set(futs)
        try:   # 부르는 쪽이 중간에 그만둬도(제너레이터를 닫아도) 작업 프로세스가 남지 않게 한다
            while pending and stuck is None:
                if cancelled and cancelled():
                    return
                done, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                for f in done:
                    p = futs[f][0]
                    finished.add(p)
                    try:
                        text = f.result()
                    except Exception:  # noqa: BLE001
                        text = ""
                    if progress and name_of:
                        progress(name_of(p))
                    yield p, text
                now = time.time()
                for f in pending:
                    if f.running():
                        started.setdefault(f, now)
                        if now - started[f] > STUCK_SECONDS:
                            stuck = f
                            break
            if stuck is None:
                return
        finally:
            _kill(pool)   # 끝났으면 할 일이 없고, 멈춘 파일이 있으면 그 프로세스를 죽인다
        finished.add(futs[stuck][0])      # 멈춘 파일: 이름만 색인하고 나머지는 새 프로세스로 이어서
        yield futs[stuck][0], ""
        todo = [t for t in todo if t[0] not in finished]


def sql_cond(node, params):
    if node[0] == "WORD":
        params.append(node[1].encode("utf-8"))
        return "instr(hay, ?) > 0"
    if node[0] == "TAG":
        params.append(json.dumps(node[1], ensure_ascii=False))
        return "EXISTS (SELECT 1 FROM annot WHERE annot.path = docs.path AND instr(annot.tags, ?) > 0)"
    left, right = sql_cond(node[1], params), sql_cond(node[2], params)
    return f"({left} {'AND' if node[0] in ('AND', 'NOT') else 'OR'}{' NOT' if node[0] == 'NOT' else ''} {right})"


class Combined:
    """노트 색인과 문서 색인을 하나처럼 검색한다('모든 파일'): query_hits 결과를 합친다(노트 키는 상대 경로, 문서 키는 절대 경로라 겹치지 않는다)"""

    def __init__(self, *indexes):
        self.indexes = indexes

    def query_hits(self, node, words, scoring=False):
        hits = {}
        for ix in self.indexes:
            hits.update(ix.query_hits(node, words, scoring))
        return hits


def remove_old_export(root):
    """예전에 폰으로 보내던 가져온 문서 요약 폴더(<노트 폴더>/.imported)를 치운다(이제 쓰지 않는다). 앱이 만든 파일(docs.jsonl·meta.json·임시 파일·동기화 표지)만
    들어 있을 때만 지우고, 다른 것이 있으면 건드리지 않는다. 지웠으면 True"""
    d = os.path.join(root, ".imported")
    if not os.path.isdir(d):
        return False
    try:
        names = os.listdir(d)
    except OSError:
        return False
    if not all(n in ("docs.jsonl", "meta.json") or n.endswith(".tmp") or n.startswith(".stfolder") for n in names):
        return False
    shutil.rmtree(d, ignore_errors=True)
    return not os.path.exists(d)


class Doc(dict):
    """가져온 문서 한 개의 요약. 목록에는 노트처럼 나오고, 글은 DB 에서 읽는다"""
    is_doc = True

    def read(self):
        return self["_index"].body(self["path"])


class DocIndex:
    """가져온 폴더 목록(설정)과 문서 색인(DB). 앱을 껐다 켜도 남고, 바뀐 파일만 다시 읽는다."""

    def __init__(self):
        self.db_path = os.path.join(os.path.dirname(st.config_path()), "docs-index.db")
        self.content_search = bool(st.read_config().get("docContentSearch", False))

    # ---- 설정 (config.json 의 "imports")
    def cfg(self):
        c = st.read_config().get("imports", {})
        folders = [f for f in c.get("folders", []) if isinstance(f, dict) and f.get("path")]
        exts = [e for e in c.get("exts", DEFAULT_EXTS) if isinstance(e, str)]
        return {"folders": folders, "exts": exts or list(DEFAULT_EXTS), "content": bool(c.get("content", True))}

    def save_cfg(self, c):
        st.write_config(imports=c)

    @staticmethod
    def fid(path):
        return hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()[:10]

    def folders(self):
        return [dict(f, id=self.fid(f["path"])) for f in self.cfg()["folders"]]

    def add_folder(self, path):
        c = self.cfg()
        path = os.path.abspath(path)
        if any(os.path.normcase(f["path"]) == os.path.normcase(path) for f in c["folders"]):
            return False
        c["folders"].append({"path": path, "name": os.path.basename(path.rstrip("\\/")) or path})
        self.save_cfg(c)
        conn = self._db()
        try:
            fid = self.fid(path)
            conn.execute("INSERT OR REPLACE INTO docs SELECT * FROM docs_retained WHERE folder=?", (fid,))
            conn.execute("DELETE FROM docs_retained WHERE folder=?", (fid,))
            conn.execute("DELETE FROM removed_folders WHERE folder=?", (fid,))
            conn.commit()
        finally:
            conn.close()
        return True

    def remove_folder(self, fid):
        c = self.cfg()
        if not any(self.fid(f["path"]) == fid for f in c["folders"]):
            return
        c["folders"] = [f for f in c["folders"] if self.fid(f["path"]) != fid]
        self.save_cfg(c)
        conn = self._db()
        try:   # 원본 파일과 별도로 저장한 태그·메모는 유지한다
            conn.execute("DELETE FROM docs_retained WHERE folder=?", (fid,))
            conn.execute("INSERT INTO docs_retained SELECT * FROM docs WHERE folder=?", (fid,))
            conn.execute("DELETE FROM docs WHERE folder=?", (fid,))
            conn.execute("INSERT OR REPLACE INTO removed_folders VALUES (?, ?)", (fid, time.time() + 3 * 86400))
            conn.commit()
        finally:
            conn.close()

    # ---- DB
    def _db(self):
        ready = getattr(self, "_ready", None) == (self.db_path, DOC_VERSION) and os.path.exists(self.db_path)   # 이 객체가 이미 표를 맞춰 둔 DB 는 연결만 한다
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute("PRAGMA synchronous=NORMAL")
        if ready:
            if time.time() - self._swept > 3600:   # 오래 켜 둬도 3일 지난 보관 색인은 지워지게 한 시간마다 훑는다
                self._sweep(conn)
            return conn
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        ver = conn.execute("SELECT v FROM meta WHERE k='version'").fetchone()
        if not ver or ver[0] != str(DOC_VERSION):
            conn.execute("DROP TABLE IF EXISTS docs")
            conn.execute("DROP TABLE IF EXISTS docs_retained")
            conn.execute("DROP TABLE IF EXISTS removed_folders")
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('version', ?)", (str(DOC_VERSION),))
        conn.execute("CREATE TABLE IF NOT EXISTS docs (path TEXT PRIMARY KEY, folder TEXT, ext TEXT, size INTEGER, mtime_ns INTEGER, "
                     "mtime REAL, ctime REAL, title TEXT, hay BLOB, body BLOB, content INTEGER, nhay BLOB)")
        conn.execute("CREATE INDEX IF NOT EXISTS docs_folder ON docs(folder)")
        conn.execute("DROP TABLE IF EXISTS docs_old")
        if "nhay" not in [r[1] for r in conn.execute("PRAGMA table_info(docs)")]:
            conn.execute("ALTER TABLE docs ADD COLUMN nhay BLOB")
        # 뺀 폴더의 색인은 검색 대상과 분리해 3일간 보관한다. 앱을 껐던 기간도 포함한다.
        conn.execute("CREATE TABLE IF NOT EXISTS docs_retained AS SELECT * FROM docs WHERE 0")
        conn.execute("CREATE INDEX IF NOT EXISTS retained_folder ON docs_retained(folder)")
        conn.execute("CREATE TABLE IF NOT EXISTS removed_folders (folder TEXT PRIMARY KEY, expires REAL)")
        self._sweep(conn)
        # 내가 붙인 태그·메모. 원본 파일은 건드리지 않고 여기에만 적으며, docs 표를 다시 만들어도(색인 판이 바뀌어도) 남는다
        conn.execute("CREATE TABLE IF NOT EXISTS annot (path TEXT PRIMARY KEY, tags TEXT, memo TEXT)")
        # 폴더에 붙인 태그(노트북·가져온 폴더). 폴더 자체에만 붙고 안의 노트·파일에는 붙지 않는다. key 는 노트북·가져온 폴더 목록의 키
        conn.execute("CREATE TABLE IF NOT EXISTS ftag (key TEXT PRIMARY KEY, tags TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS fmemo (key TEXT PRIMARY KEY, memo TEXT)")   # 폴더 메모(노트 본문처럼 글을 적는 칸)
        if conn.execute("SELECT v FROM meta WHERE k='title_only_search'").fetchone() != ("1",):
            rows = [(self.title_hay(title, ext), path)
                    for path, title, ext in conn.execute("SELECT path, title, ext FROM docs")]
            conn.executemany("UPDATE docs SET nhay=? WHERE path=?", rows)
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('title_only_search', '1')")
        conn.commit()
        # 지운 색인이 남긴 빈 공간을 돌려준다. 빈 공간이 쌓여도 파일이 줄지 않던 문제를 막는다(예전 파일은 한 번 전체 정리가 필요)
        if conn.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            conn.execute("VACUUM")
        self._ready = (self.db_path, DOC_VERSION)
        return conn

    def _sweep(self, conn):
        """3일 보관이 끝난 뺀 폴더의 색인을 지운다"""
        now = time.time()
        conn.execute("DELETE FROM docs_retained WHERE folder IN (SELECT folder FROM removed_folders WHERE expires<=?)", (now,))
        conn.execute("DELETE FROM removed_folders WHERE expires<=?", (now,))
        conn.commit()
        self._swept = now

    # ---- 태그·메모
    def annots(self):
        """{경로: (태그 목록, 메모)}"""
        conn = self._db()
        try:
            return {p: (json.loads(t or "[]"), m or "") for p, t, m in conn.execute("SELECT path, tags, memo FROM annot")}
        finally:
            conn.close()

    @staticmethod
    def make_hay(title, rel, text, tags, memo):
        """검색용 사본: 이름·경로·본문에 내가 붙인 태그와 메모도 넣어서 함께 찾아지게"""
        extra = " ".join("#" + t for t in tags) + "\n" + memo if (tags or memo) else ""
        return (title + "\n" + rel + "\n" + text + ("\n" + extra if extra else "")).lower().encode("utf-8", "ignore")

    @staticmethod
    def title_hay(title, ext):
        return (title + "." + ext).lower().encode("utf-8", "ignore")

    def set_annot(self, path, tags=None, memo=None, add_tags=()):
        """태그나 메모를 바꾼다(None 이면 그대로). 검색용 사본도 새로 만든다. 둘 다 비면 기록을 지운다"""
        roots = {self.fid(f["path"]): f["path"] for f in self.cfg()["folders"]}
        conn = self._db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT folder, title, body, ext FROM docs WHERE path=?", (path,)).fetchone()
            if not row or row[0] not in roots:
                return False
            old = conn.execute("SELECT tags, memo FROM annot WHERE path=?", (path,)).fetchone()
            cur_tags = json.loads(old[0] or "[]") if old else []
            cur_memo = (old[1] or "") if old else ""
            tags = cur_tags if tags is None else list(dict.fromkeys(tags))
            have = {t.casefold() for t in tags}
            for tag in add_tags:
                if tag.casefold() not in have:
                    tags.append(tag)
                    have.add(tag.casefold())
            memo = cur_memo if memo is None else memo.strip()
            if tags or memo:
                conn.execute("INSERT OR REPLACE INTO annot VALUES (?,?,?)", (path, json.dumps(tags, ensure_ascii=False), memo))
            else:
                conn.execute("DELETE FROM annot WHERE path=?", (path,))
            text = zlib.decompress(row[2]).decode("utf-8", "ignore") if row[2] else ""
            rel = os.path.relpath(path, roots[row[0]])
            conn.execute("UPDATE docs SET hay=?, nhay=? WHERE path=?",
                         (self.make_hay(row[1], rel, text, tags, memo), self.title_hay(row[1], row[3]), path))
            conn.commit()
            return True
        finally:
            conn.close()

    def folder_tags(self):
        """{폴더 키: [태그]} (노트북·가져온 폴더에 붙인 태그)"""
        conn = self._db()
        try:
            return {k: json.loads(t or "[]") for k, t in conn.execute("SELECT key, tags FROM ftag")}
        finally:
            conn.close()

    def folder_memos(self):
        conn = self._db()
        try:
            return {k: m or "" for k, m in conn.execute("SELECT key, memo FROM fmemo")}
        finally:
            conn.close()

    def set_folder_memo(self, key, memo):
        """폴더 메모를 바꾼다. 비면 기록을 지운다"""
        memo = (memo or "").strip()
        conn = self._db()
        try:
            if memo:
                conn.execute("INSERT OR REPLACE INTO fmemo VALUES (?,?)", (key, memo))
            else:
                conn.execute("DELETE FROM fmemo WHERE key=?", (key,))
            conn.commit()
        finally:
            conn.close()

    def move_folder_meta(self, old, new):
        """노트북 이름을 바꾸면 그 폴더와 하위 폴더에 붙인 태그·메모를 새 경로로 옮긴다"""
        conn = self._db()
        try:
            for table in ("ftag", "fmemo"):
                for (k,) in conn.execute(f"SELECT key FROM {table}").fetchall():
                    if k == old or k.startswith(old + "/"):
                        conn.execute(f"UPDATE OR REPLACE {table} SET key=? WHERE key=?", (new + k[len(old):], k))
            conn.commit()
        finally:
            conn.close()

    def drop_folder_meta(self, keys):
        """없어진 폴더의 태그·메모 기록을 지운다"""
        conn = self._db()
        try:
            for k in keys:
                conn.execute("DELETE FROM ftag WHERE key=?", (k,))
                conn.execute("DELETE FROM fmemo WHERE key=?", (k,))
            conn.commit()
        finally:
            conn.close()

    def set_folder_tags(self, key, tags):
        """폴더 태그를 바꾼다. 비면 기록을 지운다"""
        tags = list(dict.fromkeys(tags))
        conn = self._db()
        try:
            if tags:
                conn.execute("INSERT OR REPLACE INTO ftag VALUES (?,?)", (key, json.dumps(tags, ensure_ascii=False)))
            else:
                conn.execute("DELETE FROM ftag WHERE key=?", (key,))
            conn.commit()
        finally:
            conn.close()

    def tag_counts(self):
        """가져온 문서에 붙인 태그별 개수"""
        out = {}
        conn = self._db()
        try:
            for (t,) in conn.execute("SELECT annot.tags FROM annot JOIN docs ON docs.path = annot.path"):
                for tag in json.loads(t or "[]"):
                    out[tag] = out.get(tag, 0) + 1
        finally:
            conn.close()
        return out

    def untagged_count(self):
        """태그가 없는 가져온 문서 수"""
        conn = self._db()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM docs d LEFT JOIN annot a ON a.path=d.path "
                "WHERE a.path IS NULL OR a.tags IS NULL OR a.tags IN ('', '[]')"
            ).fetchone()
            return row[0]
        finally:
            conn.close()

    def rename_tags(self, olds, new, progress=None):
        """가져온 문서의 여러 태그를 한 번 읽고 한 트랜잭션으로 저장한다."""
        olds = set(olds) - {new}
        roots = {self.fid(f["path"]): f["path"] for f in self.cfg()["folders"]}
        conn = self._db()
        changed = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT d.path,d.folder,d.title,d.body,d.ext,a.tags,a.memo FROM docs d JOIN annot a ON a.path=d.path").fetchall()
            for i, (path, fid, title, body, ext, raw_tags, memo) in enumerate(rows):
                tags = json.loads(raw_tags or "[]")
                if fid not in roots or not olds.intersection(tags):
                    continue
                moved = [t for t in tags if t not in olds]
                if new and new not in moved:
                    moved.append(new)
                if moved or memo:
                    conn.execute("UPDATE annot SET tags=? WHERE path=?", (json.dumps(moved, ensure_ascii=False), path))
                else:
                    conn.execute("DELETE FROM annot WHERE path=?", (path,))
                text = zlib.decompress(body).decode("utf-8", "ignore") if body else ""
                rel = os.path.relpath(path, roots[fid])
                conn.execute("UPDATE docs SET hay=? WHERE path=?", (self.make_hay(title, rel, text, moved, memo or ""), path))
                changed += 1
                if progress and changed % 50 == 0:
                    progress(i + 1, len(rows))
            conn.commit()
            return changed
        finally:
            conn.close()  # 예외가 났으면 진행 중인 트랜잭션은 롤백된다.

    def tag_use_count(self, tags):
        want = set(tags)
        conn = self._db()
        try:
            return sum(1 for (raw,) in conn.execute("SELECT a.tags FROM annot a JOIN docs d ON d.path=a.path")
                       if want.intersection(json.loads(raw or "[]")))
        finally:
            conn.close()

    def scan(self, progress=None, cancelled=None, only=None):
        """가져온 폴더를 훑어 새로 생기거나 바뀐 파일만 읽고, 사라진 파일은 색인에서 뺀다 → (읽은 수, 뺀 수, 총 수)
        content=False(문서 안 검색 끔)면 글은 뽑지 않고 파일 이름만 색인한다.
        pdf·Office 는 오래 걸리고 멈출 수도 있어서 다른 프로세스에서 나눠 읽는다(앱 화면이 얼지 않는다)."""
        cfg = self.cfg()
        exts = {e.lower().lstrip(".") for e in cfg["exts"]}
        content = cfg["content"]
        conn = self._db()
        count = {"done": 0, "removed": 0, "total": 0}
        try:
            for f in cfg["folders"]:
                fid = self.fid(f["path"])
                if only and fid != only:
                    continue
                cached = {p: (sz, mt, ct) for p, sz, mt, ct in conn.execute(
                    "SELECT path, size, mtime_ns, content FROM docs WHERE folder=?", (fid,))}
                seen, todo = set(), {}
                for dirpath, dirs, files in os.walk(f["path"]):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in ("$recycle.bin", "system volume information")]
                    for name in files:
                        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                        if ext not in exts or name.startswith("~$"):
                            continue
                        p = os.path.join(dirpath, name)
                        try:
                            stt = os.stat(p)
                        except OSError:
                            continue
                        seen.add(p)
                        ent = cached.get(p)
                        if ent and ent[0] == stt.st_size and ent[1] == stt.st_mtime_ns and bool(ent[2]) == content:
                            continue
                        todo[p] = (name, ext, stt)
                count["total"] += len(seen)
                ann = self.annots() if todo else {}
                batch, n = [], [0]

                def add(p, text):
                    name, ext, stt = todo[p]
                    title = os.path.splitext(name)[0]
                    tags, memo = ann.get(p, ([], ""))   # 내가 붙인 태그·메모도 검색 대상에 넣는다
                    rel = os.path.relpath(p, f["path"])
                    batch.append((p, fid, ext, stt.st_size, stt.st_mtime_ns, stt.st_mtime, getattr(stt, "st_birthtime", stt.st_ctime),
                                  title, self.make_hay(title, rel, text, tags, memo), zlib.compress(text.encode("utf-8", "ignore"), 3),
                                  1 if content else 0, self.title_hay(title, ext)))
                    count["done"] += 1
                    n[0] += 1
                    if len(batch) >= 40:
                        conn.executemany("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                        conn.commit()
                        batch.clear()
                    if progress:
                        progress(n[0], len(todo), f"읽는 중 — {name}  ")
                light = [p for p, (name, ext, stt) in todo.items() if not (content and ext in HEAVY_EXT)]
                heavy = [(p, todo[p][1], todo[p][2].st_size) for p in todo if content and todo[p][1] in HEAVY_EXT]
                for p in light:
                    if cancelled and cancelled():
                        break
                    add(p, extract(p, todo[p][1], todo[p][2].st_size) if content else "")
                if heavy and not (cancelled and cancelled()):
                    for p, text in heavy_results(heavy, cancelled, name_of=lambda q: todo[q][0],
                                                 progress=(lambda name: progress(n[0], len(todo), f"읽는 중 — {name}  ")) if progress else None):
                        add(p, text)
                if batch:
                    conn.executemany("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                gone = [(p,) for p in cached if p not in seen]
                if gone and not (cancelled and cancelled()):
                    conn.executemany("DELETE FROM docs WHERE path=?", gone)
                    count["removed"] += len(gone)
                conn.commit()
            conn.execute("PRAGMA incremental_vacuum")   # 지워진 색인의 빈 공간을 파일에서 돌려준다
        finally:
            conn.close()
        return count["done"], count["removed"], count["total"]

    # ---- 목록·검색
    def list_docs(self, fid=None):
        """색인된 문서 목록(글은 읽지 않는다). fid=None 이면 가져온 모든 폴더"""
        names = {self.fid(f["path"]): f for f in self.cfg()["folders"]}
        conn = self._db()
        try:
            q = "SELECT path, folder, ext, size, mtime, ctime, title FROM docs" + (" WHERE folder=?" if fid else "")
            rows = conn.execute(q, (fid,) if fid else ()).fetchall()
            ann = {p: (json.loads(t or "[]"), m or "") for p, t, m in conn.execute("SELECT path, tags, memo FROM annot")}
        finally:
            conn.close()
        out = []
        for p, folder, ext, size, mt, ct, title in rows:
            if folder not in names:
                continue
            tags, memo = ann.get(p, ([], ""))
            out.append(Doc(nb="@doc:" + folder, key=p, path=p, title=title + "." + ext, size=size, mtime=mt, ctime=ct, file_mtime=mt,
                           tags=set(tags), memo=memo, ext=ext, root=names[folder]["path"], _index=self))
        return out

    def counts(self):
        conn = self._db()
        try:
            return dict(conn.execute("SELECT folder, COUNT(*) FROM docs GROUP BY folder"))
        finally:
            conn.close()

    def subfolders(self, fid):
        """가져온 폴더의 색인된 파일을 포함하는 하위 폴더와 각 폴더의 하위 파일 수."""
        folder = next((f for f in self.folders() if f["id"] == fid), None)
        if not folder:
            return {}
        root = os.path.abspath(folder["path"])
        root_key = os.path.normcase(root)
        conn = self._db()
        try:
            paths = [row[0] for row in conn.execute("SELECT path FROM docs WHERE folder=?", (fid,))]
        finally:
            conn.close()
        counts = {}
        for path in paths:
            parent = os.path.abspath(os.path.dirname(path))
            try:
                inside = os.path.normcase(os.path.commonpath((root, parent))) == root_key
            except ValueError:
                inside = False
            if not inside or os.path.normcase(parent) == root_key:
                continue
            rel = os.path.relpath(parent, root).replace("\\", "/")
            parts = rel.split("/")
            for i in range(1, len(parts) + 1):
                key = "/".join(parts[:i])
                counts[key] = counts.get(key, 0) + 1
        return counts

    def body(self, path):
        conn = self._db()
        try:
            row = conn.execute("SELECT body FROM docs WHERE path=?", (path,)).fetchone()
        finally:
            conn.close()
        return zlib.decompress(row[0]).decode("utf-8", "ignore") if row and row[0] else ""

    def query_hits(self, node, words, scoring=False):
        """검색식에 맞는 문서 → {경로: 점수} (노트 색인(store.Store.query_hits)과 같은 모양이라 search.run 에 그대로 쓴다)"""
        params = []
        cond = sql_cond(node, params)
        col = "hay" if self.content_search else "nhay"
        cond = cond.replace("instr(hay,", f"instr({col},")
        conn = self._db()
        try:
            if not scoring:
                return {k: 0.0 for (k,) in conn.execute(f"SELECT path FROM docs WHERE {cond}", params)}
            ws = [w for w in words if w]
            hits = {}
            for k, hay in conn.execute(f"SELECT path, {col} FROM docs WHERE {cond}", params):
                text = bytes(hay).decode("utf-8", "ignore")
                hits[k] = 1000 * sum(text.count(w) for w in ws) / max(1, len(text))
            return hits
        finally:
            conn.close()
