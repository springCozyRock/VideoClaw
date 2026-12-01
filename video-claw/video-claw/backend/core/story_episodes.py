"""Plan episodes against immutable character offsets in the uploaded story."""
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
import re

from core.entity_intake import check_mentions

NUMBER = r"(?:[0-9０-９]+|[零〇一二三四五六七八九十百千万两]+|[IVXLCDM]+)"
EN_NUMBER = rf"(?:{NUMBER}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:-\w+)?)"
CHAPTER = re.compile(rf"^(?:第\s*{NUMBER}\s*[章节回集卷部]|(?:chapter|episode)\s+{EN_NUMBER}\b)(?:\s.*|[：:、.．—–-].*|[\u3400-\u9fff].*)?$", re.I)
AUX = re.compile(r"^(?:dedication|edition information|copyright|table of contents|contents|献词|献辞|版权信息|目录|版本信息)[:：]?$", re.I)
WINDOW = 14000


@dataclass(frozen=True)
class Passage:
    start: int
    end: int
    text: str


def source_path(session_id):
    from config import settings
    if not re.fullmatch(r"[0-9a-zA-Z_-]+", session_id):
        raise ValueError("无效的项目编号")
    return Path(settings.RESULT_DIR) / "story_sources" / (session_id + ".txt")


def batches(rows):
    batch, size = [], 0
    for number, value in rows:
        cost = len(value) + len(str(number)) + 4
        if batch and size + cost > WINDOW:
            yield batch
            batch, size = [], 0
        batch.append((number, value))
        size += cost
    if batch:
        yield batch


def numbered(rows):
    return "\n".join(f"{i} {s}" for i, s in rows)


def index_story(text):
    """Return readable source units, chapter starts, and the adapted source extent."""
    headings, markdown = [], []
    lines = list(re.finditer(r"[^\r\n]+", text))
    for line in lines:
        label = line[0].strip().lstrip("\ufeff").strip()
        md = re.fullmatch(r"(#{1,6})\s+(.+?)\s*#*", label)
        if md:
            label = md[2]
            markdown.append((len(md[1]), line.start(), label))
        label = label.strip("*").strip()
        if len(label) <= 100 and CHAPTER.fullmatch(label):
            headings.append((line.start(), label))
    if not headings:
        # Sibling Markdown headings can name chapters without numbering.
        for level in sorted({row[0] for row in markdown}):
            peers = [(pos, title) for depth, pos, title in markdown
                     if depth == level and not AUX.fullmatch(title)]
            if len(peers) >= 2:
                headings = peers
                break
    first, last = 0, len(text)
    if headings:
        first_heading = headings[0][0]
        prefix = text[:first_heading].strip()
        prefix_sections = [s for _, pos, s in markdown if pos < first_heading]
        if prefix and (all(line.lstrip().startswith("#") for line in prefix.splitlines() if line.strip())
                       or (prefix_sections and AUX.fullmatch(prefix_sections[-1]))):
            first = first_heading
        last = next((pos for _, pos, s in markdown if pos > headings[-1][0] and AUX.fullmatch(s)), last)
    units = []
    # Keep sentence boundaries available in a single unformatted paragraph.
    for line in lines:
        if not first <= line.start() < last or not line[0].strip():
            continue
        start = line.start()
        for m in re.finditer(r"""[。！？!?]+[”’」』"']*|\.(?:[”"']+)?(?=\s|$)""", line[0]):
            stop = line.start() + m.end()
            if text[start:stop].strip():
                units.append(Passage(start, stop, text[start:stop].strip()))
                start = stop
        if text[start:line.end()].strip():
            units.append(Passage(start, line.end(), text[start:line.end()].strip()))
    # Bound a single unpunctuated source unit without discarding characters.
    pieces = []
    for unit in units:
        for start in range(unit.start, unit.end, 1200):
            end = min(unit.end, start + 1200)
            pieces.append(Passage(start, end, text[start:end]))
    if not pieces:
        raise ValueError("故事原文为空")
    return pieces, headings, first, last


def checked_ranges(answer, first, last, count=None, *, require_title=True):
    if not isinstance(answer, list) or not answer:
        raise ValueError("Return a nonempty list of source ranges")
    if count is not None and len(answer) != count:
        raise ValueError("Incorrect number of episodes")
    cursor = first
    for row in answer:
        if not isinstance(row, dict) or type(row.get("end")) is not int or not cursor <= row["end"] <= last:
            raise ValueError("Source end numbers must increase strictly and remain in range")
        if not isinstance(row.get("summary"), str) or not row["summary"].strip():
            raise ValueError("Each item needs an event summary")
        if require_title and (not isinstance(row.get("title"), str) or not row["title"].strip()):
            raise ValueError("Each episode needs a title")
        cursor = row["end"] + 1
    if cursor != last + 1:
        raise ValueError("The plan does not cover the end of the source")
    return answer


def _plan_range(units, first, last, count, request, ask):
    items = [(i, units[i-1].text) for i in range(first, last+1)]
    while True:
        groups = list(batches(items))
        if len(groups) == 1:
            break
        condensed = []
        start = first
        for group in groups:
            end = group[-1][0]
            endpoints = {number for number, _ in group}
            def check(notes, start=start, end=end, endpoints=endpoints):
                checked_ranges(notes, start, end, require_title=False)
                if any(n["end"] not in endpoints for n in notes):
                    raise ValueError("Use only end numbers printed in this batch")
                if len(notes) > 10 or any(len(n["summary"]) > 420 for n in notes):
                    raise ValueError("Use at most ten items per batch, each at most 420 characters")
                return notes
            notes = ask("story_read", check, source=numbered(group),
                        instructions=request.get("instructions", ""), validation_feedback="")
            condensed.extend((n["end"], n["summary"]) for n in notes)
            start = end + 1
        if sum(len(s) + 12 for _, s in condensed) >= sum(len(s) + 12 for _, s in items):
            raise ValueError("阅读摘要未压缩，请重试")
        items = condensed

    visible = {end for end, _ in items}
    plan_count = min(count, len(items)) if count is not None else None

    def check_plan(answer):
        checked_ranges(answer, first, last, plan_count)
        if any(row["end"] not in visible for row in answer):
            raise ValueError("Choose episode ends from the numbers shown in the source")
        return answer

    rows = ask("story_plan", check_plan, source=numbered(items), count=plan_count,
               instructions=request.get("instructions", ""), validation_feedback="")
    if count is None or count == len(rows):
        return rows

    # Every visible event already has one slot. Distribute the remaining slots
    # by the number of original boundaries available inside each event.
    extra = count - len(rows)
    capacity = last - first + 1 - len(rows)
    refined = []
    start = first
    carry = 0
    for row in rows:
        end = row["end"]
        additional, carry = divmod(carry + extra * (end - start), capacity)
        if additional:
            refined.extend(_plan_range(units, start, end, additional + 1, request, ask))
        else:
            refined.append(row)
        start = end + 1
    return refined


def plan_story(text, count, request, ask):
    units, headings, first, last = index_story(text)
    if count is not None and (type(count) is not int or not 1 <= count <= len(units)):
        raise ValueError("指定集数超出可用的原文单元数量")
    if headings and count is None:
        starts = [unit.start for unit in units]
        ends = [bisect_left(starts, pos) for pos, _ in headings[1:]] + [len(units)]
        rows = [dict(title=title, end=end) for (_, title), end in zip(headings, ends)]
    else:
        rows = _plan_range(units, 1, len(units), count, request, ask)
    episodes = []
    start = first
    for i, row in enumerate(rows, 1):
        end = units[row["end"]].start if row["end"] < len(units) else last
        episodes.append(dict(episode_number=i, act_title=row["title"], source_start=start,
                             source_end=end, summary=row.get("summary", "")))
        start = end
    return episodes


def adapt_story(text, plan, request, ask, progress, episode_number=None):
    if episode_number is not None and (
        type(episode_number) is not int or episode_number not in {e["episode_number"] for e in plan}
    ):
        raise ValueError("请选择分集方案中已有的集数")
    units, _, _, _ = index_story(text)
    starts = [u.start for u in units]
    episodes = []
    for i, ep in enumerate(plan):
        if episode_number is not None and ep["episode_number"] != episode_number:
            continue
        progress(i + 1, len(plan))
        left = bisect_left(starts, ep["source_start"])
        right = bisect_left(starts, ep["source_end"])
        output = []
        parts = []
        for group in batches([(n + 1, units[n].text) for n in range(left, right)]):
            first, last = group[0][0], group[-1][0]
            def check(paragraphs):
                if not isinstance(paragraphs, list) or not paragraphs:
                    raise ValueError("Return one or more screenplay paragraphs")
                cursor = first
                for paragraph in paragraphs:
                    end = paragraph.get("end") if isinstance(paragraph, dict) else None
                    if type(end) is not int or not cursor <= end <= last:
                        raise ValueError(f"Choose an end between {cursor} and {last}")
                    if not isinstance(paragraph.get("content"), str) or not paragraph["content"].strip():
                        raise ValueError("Each paragraph needs screenplay text")
                    excerpt = text[units[cursor-1].start:units[end-1].end]
                    check_mentions(paragraph.get("entities"), paragraph["content"] + "\n" + excerpt)
                    cursor = end + 1
                if cursor != last + 1:
                    raise ValueError(f"The final paragraph must end at {last}")
                return paragraphs

            context = dict(title=ep["act_title"])
            if ep.get("summary"):
                context["summary"] = ep["summary"]
            if output:
                context["previous_script_tail"] = output[-1]["content"][-1200:]
            if first > 1:
                context["preceding_source"] = units[first-2].text
            if last < len(units):
                context["following_source"] = units[last].text
            paragraphs = ask("story_adapt", check, source=numbered(group), context=context,
                             request={k:v for k,v in request.items() if v}, validation_feedback="")
            cursor = first
            for paragraph in paragraphs:
                end = paragraph["end"]
                pid = f"p_{i+1:02d}_{len(output)+1:02d}"
                content = paragraph["content"].strip()
                output.append(dict(paragraph_id=pid, content=content, entities=paragraph["entities"],
                                   source_start=units[cursor-1].start if parts else ep["source_start"],
                                   source_end=units[end].start if end < right else ep["source_end"]))
                parts.append(f"[{pid}]\n{content}")
                cursor = end + 1
        episodes.append(dict(**ep, content="\n\n".join(parts), paragraphs=output))
    return episodes


def sync_screenplay(episode):
    """Reconcile episode-text edits, retaining source links for identified paragraphs."""
    existing = {p["paragraph_id"]: p for p in episode.get("paragraphs", [])}
    number = episode["episode_number"]
    text = episode["content"].strip()
    blocks = re.split(r"(?m)^\[(p_\d+_\d+)\][ \t]*\r?$", text)
    entries = [(None, blocks[0])] if blocks[0].strip() else []
    entries.extend(zip(blocks[1::2], blocks[2::2]))
    occupied = set(existing) | set(blocks[1::2])
    rows = []
    used = set()
    n = 1
    for pid, body in entries:
        if not body.strip():
            continue
        if not pid or pid in used or not pid.startswith(f"p_{number:02d}_"):
            while f"p_{number:02d}_{n:02d}" in occupied:
                n += 1
            pid = f"p_{number:02d}_{n:02d}"
            occupied.add(pid)
        used.add(pid)
        row = dict(existing.get(pid, {}))
        if row.get("content") != body.strip():
            row.pop("entities", None)
        rows.append(dict(row, paragraph_id=pid, content=body.strip()))
    if not rows:
        raise ValueError("剧集正文不能为空")
    episode["paragraphs"] = rows
    episode["content"] = "\n\n".join(f"[{p['paragraph_id']}]\n{p['content']}" for p in rows)
