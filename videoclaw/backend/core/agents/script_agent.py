# -*- coding: utf-8 -*-
"""
阶段1: 编剧智能体 (直出一遍过版本)
"""

import os
import re
import json
import asyncio
import logging
from functools import partial
from datetime import datetime, timezone
from typing import Any, Optional, Dict, List

from prompts.loader import load_prompt
from .base_agent import AgentInterface

logger = logging.getLogger(__name__)

class ScriptWriterAgent(AgentInterface):
    MIN_EPISODE_LINES = 25
    MAX_EPISODE_LINES = 30

    def __init__(self):
        super().__init__(name="ScriptWriter")

    @staticmethod
    def _extract_json_from_text(text: str) -> Optional[Any]:
        text = text.strip()
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # 尝试匹配第一个 { 或 [ 到底部对应的 } 或 ]
        start_obj = text.find('{')
        start_arr = text.find('[')
        
        # 确定起始位置
        if start_obj == -1 and start_arr == -1:
            return None
        
        start = start_obj if (start_obj != -1 and (start_arr == -1 or start_obj < start_arr)) else start_arr
        end_char = '}' if start == start_obj else ']'
        end = text.rfind(end_char)

        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        return None

    def _gen_id(self, prefix: str = "char") -> str:
        import uuid
        return f"{prefix}_{uuid.uuid4().hex[:6]}"

    def _save_result(self, json_data: dict, sid: str):
        from config import settings as app_settings
        os.makedirs(os.path.join(app_settings.RESULT_DIR, 'script'), exist_ok=True)
        out_path = os.path.join(app_settings.RESULT_DIR, 'script', f'{sid}.json')
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(json_data, f, ensure_ascii=False, indent=2)
        logger.info(f"[ScriptWriter] script saved to {out_path}")

    def _save_progress(self, sid: str, phase: str, data: dict):
        pass

    @classmethod
    def _split_episode_blocks(cls, script_text: str) -> List[dict]:
        episode_re = re.compile(
            r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*(?:第\s*(\d+)\s*集(?![-－])|Episode\s+(\d+)\b|(?<=#)\s*(\d+)(?=\s|$))",
            re.IGNORECASE,
        )
        blocks: List[dict] = []
        current = {"episode_number": 1, "lines": []}
        seen_header = False

        for line in script_text.splitlines():
            match = episode_re.match(line.strip())
            if match:
                if seen_header and current["lines"]:
                    blocks.append(current)
                ep_no = int(next(g for g in match.groups() if g is not None))
                current = {"episode_number": ep_no, "lines": [line]}
                seen_header = True
            else:
                current["lines"].append(line)

        if current["lines"]:
            blocks.append(current)
        return blocks

    @staticmethod
    def _is_counted_script_line(line: str) -> bool:
        text = line.strip()
        if not text:
            return False
        if re.match(r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*(?:第\s*\d+\s*集(?![-－])|Episode\s+\d+\b)", text, re.IGNORECASE):
            return False
        if re.match(r"^\s*(?:\*\*)?\s*(?:第\s*\d+\s*集[-－]第\s*\d+\s*场|\d+\s*[-－]\s*\d+\b)", text, re.IGNORECASE):
            return False
        if re.match(r"^#{1,6}\s+\d+(?:\s|$)", text) or (text.startswith("[") and text.endswith("]")):
            return False
        if text.startswith("**") and text.endswith("**"):
            return False
        if re.match(r"^(人物|角色|Characters)\s*[:：]", text, re.IGNORECASE):
            return False
        return True

    @classmethod
    def _script_length_stats(cls, script_text: str) -> List[dict]:
        stats: List[dict] = []
        for block in cls._split_episode_blocks(script_text):
            counted = [line for line in block["lines"] if cls._is_counted_script_line(line)]
            stats.append({
                "episode_number": block["episode_number"],
                "line_count": len(counted),
                "too_long": len(counted) > cls.MAX_EPISODE_LINES,
            })
        return stats

    @classmethod
    def _length_feedback(cls, stats: List[dict]) -> str:
        return "\n".join(
            f"- Episode {item['episode_number']}: {item['line_count']} lines"
            for item in stats
        )

    @staticmethod
    def _expected_episode_numbers(episodes: int) -> List[int]:
        return list(range(1, max(1, int(episodes)) + 1))

    @classmethod
    def _episode_numbers_from_script(cls, script_text: str) -> List[int]:
        return [
            int(block["episode_number"])
            for block in cls._split_episode_blocks(script_text)
            if block.get("lines")
        ]

    @classmethod
    def _episode_count_feedback(cls, script_text: str, episodes: int) -> str:
        expected = cls._expected_episode_numbers(episodes)
        found = cls._episode_numbers_from_script(script_text)
        missing = [num for num in expected if num not in found]
        extra = [num for num in found if num not in expected]
        return (
            f"Target: {episodes} episodes. Expected numbers: {expected}. "
            f"Found: {found}. Missing: {missing}. Extra: {extra}."
        )

    @classmethod
    def _episode_count_matches(cls, script_text: str, episodes: int) -> bool:
        found = sorted(set(cls._episode_numbers_from_script(script_text)))
        return found == cls._expected_episode_numbers(episodes)

    @classmethod
    def _build_episodes_from_script_text(cls, script_text: str, expected_episodes: int) -> List[dict]:
        episodes: List[dict] = []
        for block in cls._split_episode_blocks(script_text):
            ep_no = int(block.get("episode_number") or len(episodes) + 1)
            if ep_no < 1 or ep_no > expected_episodes:
                continue
            content = "\n".join(block.get("lines") or []).strip()
            if not content:
                continue
            episodes.append({
                "episode_number": ep_no,
                "act_title": block["lines"][0].strip("#* ") if block["lines"] else str(ep_no),
                "content": content,
            })
        deduped: Dict[int, dict] = {}
        for ep in episodes:
            deduped[ep["episode_number"]] = ep
        return [deduped[num] for num in cls._expected_episode_numbers(expected_episodes) if num in deduped]

    async def _production_acts(self, data, text, count):
        from core.production import bind_scenes, validated_ask
        numbered = "\n".join(f"{i} {line}" for i, line in enumerate(text.splitlines(), 1))
        def validate(acts):
            from core.agents.storyboard_agent import StoryboardAgent
            episodes = bind_scenes(text, acts, None, count)
            for episode in episodes:
                for scene in episode["scenes"]:
                    _, units = StoryboardAgent._annotate_episode_script(scene["content"], [], [])
                    if not units:
                        raise ValueError(f"{scene['scene_id']} has no playable line. Keep headings and cast with their action.")
            return episodes

        return await asyncio.to_thread(
            validated_ask, self, data, "production_acts",
            validate, category="script",
            episodes=count, script_text=numbered, catalog={},
        )

    async def _finalize_visual_style(self, params, script):
        if params.get("video_generation_mode") == "segment":
            from core.project_visual_style import resolve_project_visual_style
            script["visual_style"] = await asyncio.to_thread(resolve_project_visual_style, self, params, script)

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        if intervention and "modified_script" in intervention:
            modified = intervention["modified_script"]
            sid = input_data.get("session_id", "")
            if isinstance(modified, str):
                modified = self._extract_json_from_text(modified) or {}
            params = self._merge_session_params(input_data)
            if params.get("video_generation_mode") == "segment":
                for ep_no, ep in enumerate(modified["episodes"], 1):
                    ep.setdefault("episode_number", ep_no)
                    if "paragraphs" in ep:
                        from core.story_episodes import sync_screenplay
                        sync_screenplay(ep)
                    elif not ep.get("scenes"):
                        act, = await self._production_acts(params, ep["content"], 1)
                        ep["scenes"] = act["scenes"]
                        for i, scene in enumerate(ep["scenes"], 1):
                            scene["scene_id"] = f"sc_{ep['episode_number']:02d}_{i:02d}"
                        modified["asset_planning_pending"] = True
                if not modified.get("asset_catalog") or not modified.get("visual_style"):
                    modified["asset_planning_pending"] = True
            if "entity_clues" in modified and "actions" in modified["entity_clues"]:
                from core.entity_intake import msv_props
                await asyncio.to_thread(msv_props, self, params, modified)
            modified["session_id"] = sid
            await self._finalize_visual_style(params, modified)
            # 【优化】移除手动调用 self._save_result，依靠 Orchestrator 自动保存
            return {"payload": modified, "requires_intervention": False, "stage_completed": True}

        # 处理确认续写或删除续写的结果，更新script_genenration和character_design数据结构，并保存最终结果
        if intervention and intervention.get("action") in ["confirm_continue", "delete_continue"]:
            import copy
            final_data = copy.deepcopy(input_data)
            sid = final_data.get("session_id", "")
            
            if intervention.get("action") == "confirm_continue":
                new_chars = final_data.get("new_characters", [])
                new_settings = final_data.get("new_settings", [])
                new_ep_list = final_data.get("new_episodes", [])
                
                # 更新第一阶段剧本数据 (内存)
                final_data.setdefault("episodes", []).extend(new_ep_list)
                final_data.setdefault("characters", []).extend(new_chars)
                final_data.setdefault("settings", []).extend(new_settings)

                # 创建一个包含增量信息的返回结果，供 Orchestrator 钩子使用
                result_payload = copy.deepcopy(final_data)
                result_payload["new_characters"] = new_chars
                result_payload["new_settings"] = new_settings
                result_payload["new_episodes"] = new_ep_list

                logger.info(f"[ScriptWriter] Confirmed continuation. Providing incremental data to Orchestrator.")
                return {"payload": result_payload, "requires_intervention": False, "stage_completed": True}

            # 处理 delete_continue 的情况，直接丢弃新增内容，保持原有剧本数据不变
            for key in ["new_episodes", "new_characters", "new_settings", "sequel_idea"]:
                final_data.pop(key, None)
            return {"payload": final_data, "requires_intervention": False, "stage_completed": True}
        # ---------------------------------------------------- #

        segment_mode = self._merge_session_params(input_data).get("video_generation_mode") == "segment"

        def main_prompt(name):
            if segment_mode and name in {
                "generate_script","revise_script","trim_script","repair_episode_count"
            }:
                name = "production_" + name
            return load_prompt("script", name)

        async def review_and_revise(script_text, brief, llm, model, sid, web_search):
            async def query(prompt):
                return await asyncio.to_thread(self._cancellable_query, llm, prompt, [], model, False, sid, web_search)

            if segment_mode:
                prompt = load_prompt("script", "production_review_script")
                review = await query(prompt.format(script_text=script_text, brief=brief))
                if review.strip() == "NO_CHANGES":
                    return script_text
                feedback = dict(review=review, brief=brief)
            else:
                feedback = {}
                for name in ("dialogue", "plot"):
                    prompt = main_prompt("eval_" + name).format(script_text=script_text)
                    feedback[name + "_critique"] = await query(prompt)
            return await query(main_prompt("revise_script").format(script_text=script_text, **feedback))

        async def run_smart_continue():
            import copy
            sid = input_data.get("session_id", "")
            llm_model = self._require_input(input_data, "llm_model")
            web_search = input_data.get("web_search", False)
            episodes_to_add = intervention.get("episodes_to_add", 1)
            sequel_idea = intervention.get("sequel_idea", "").strip()

            from config import settings as app_settings
            from models.llm_client import LLM
            llm = LLM()

            def _log_progress(pct, msg):
                self._report_progress("智能续写", msg, pct)
                logger.info(f"[{pct}%] {msg}")

            loop = asyncio.get_running_loop()
            
            existing_episodes_text = json.dumps(input_data.get("episodes", []), ensure_ascii=False)
            existing_chars_text = json.dumps(input_data.get("characters", []), ensure_ascii=False)
            existing_settings_text = json.dumps(input_data.get("settings", []), ensure_ascii=False)
            
            last_episode_num = 0
            if input_data.get("episodes"):
                last_episode_num = input_data["episodes"][-1].get("episode_number", len(input_data["episodes"]))

            if not sequel_idea:
                _log_progress(10, "生成续写灵感...")
                idea_prompt = f"<instructions>\nSuggest one brief story direction for the next {episodes_to_add} episodes. Use the language of the series and keep it under 100 words:\n</instructions>\n\n<source>\n{existing_episodes_text}\n</source>"
                sequel_idea = await loop.run_in_executor(None, self._cancellable_query, llm, idea_prompt, [], llm_model, False, sid, web_search)
                sequel_idea = sequel_idea.strip()

            _log_progress(30, "正在生成续写剧本文本...")
            prompt_name = "smart_continue_script"
            prompt = main_prompt(prompt_name).format(
                episodes_text=existing_episodes_text,
                chars_text=existing_chars_text,
                settings_text=existing_settings_text,
                episodes_to_add=episodes_to_add,
                sequel_idea=sequel_idea,
                start_episode_num=last_episode_num + 1
            )
            
            _log_progress(45, "正在生成续写初稿...")
            sequel_script_text = await loop.run_in_executor(None, self._cancellable_query, llm, prompt, [], llm_model, False, sid, web_search)

            _log_progress(50, "正在审阅和修订续写剧本...")
            sequel_script_text = await review_and_revise(sequel_script_text, sequel_idea, llm, llm_model, sid, web_search)

            _log_progress(60, "提取新增人物/场景...")
            meta_prompt = main_prompt("meta_extract_sequel").format(
                existing_chars=existing_chars_text,
                existing_settings=existing_settings_text,
                sequel_script=sequel_script_text
            )
            meta_raw = await loop.run_in_executor(None, self._cancellable_query, llm, meta_prompt, [], llm_model, False, sid, web_search)
            meta_res = self._extract_json_from_text(meta_raw)
            meta_data = meta_res if isinstance(meta_res, dict) else {}

            new_chars = meta_data.get("new_characters", [])
            new_settings = meta_data.get("new_settings", [])
            for c in new_chars:
                c["character_id"] = self._gen_id("char")
            for s in new_settings:
                s["setting_id"] = self._gen_id("set")

            _log_progress(80, "结构化续写集数据...")
            extract_prompt = main_prompt("act_extract_sequel").format(
                sequel_script=sequel_script_text,
                start_episode_num=last_episode_num + 1,
                episodes_to_add=episodes_to_add
            )
            
            new_episodes = []
            max_retries = 3
            raw_acts = ""
            for attempt in range(max_retries):
                raw_acts = await loop.run_in_executor(None, self._cancellable_query, llm, extract_prompt, [], llm_model, False, sid, web_search)
                parsed_acts = self._extract_json_from_text(raw_acts)
                
                new_episodes.clear()
                if isinstance(parsed_acts, list):
                    for act in parsed_acts:
                        if isinstance(act, dict):
                            new_episodes.append({
                                "episode_number": act.get("episode_number"),
                                "act_title": act.get("act_title") or str(act.get('episode_number', '')),
                                "content": act.get("content", "")
                            })
                elif isinstance(parsed_acts, dict):
                    act_list = parsed_acts.get("new_episodes") or parsed_acts.get("episodes") or list(parsed_acts.values())[0]
                    if isinstance(act_list, list):
                        for act in act_list:
                            if isinstance(act, dict):
                                new_episodes.append({
                                    "episode_number": act.get("episode_number"),
                                    "act_title": act.get("act_title") or str(act.get('episode_number', '')),
                                    "content": act.get("content", "")
                                })
                
                if new_episodes:
                    break
                logger.warning(f"[ScriptWriter] Extraction failed on attempt {attempt+1}, retrying...")
                _log_progress(85, f"数据解析失败，自动进行第 {attempt+1} 次重试...")

            # 最终兜底：如果重试多次依然失败，直接将返回的文本全塞进一集里
            if not new_episodes and sequel_script_text:
                logger.error(f"[ScriptWriter] All {max_retries} attempts to parse new episodes failed.")
                new_episodes.append({
                    "episode_number": last_episode_num + 1,
                    "act_title": str(last_episode_num + 1),
                    "content": sequel_script_text.strip()
                })

            final_data = copy.deepcopy(input_data)
            final_data["new_episodes"] = new_episodes
            final_data["new_characters"] = new_chars
            final_data["new_settings"] = new_settings
            final_data["sequel_idea"] = sequel_idea
            self._save_result(final_data, sid)
            _log_progress(100, "智能续写完成")
            return final_data

        if intervention and intervention.get("action") == "smart_continue":
            result = await run_smart_continue()
            # 设置 requires_intervention=True 以触发表单确认按钮
            return {"payload": result, "requires_intervention": True, "stage_completed": False}

        source_name = self._session_meta(input_data).get("story_source_name")
        if source_name and (not intervention or intervention.get("action") == "adapt_story"):
            from core.production import validated_ask
            from core.story_episodes import adapt_story, plan_story, source_path

            params = self._merge_session_params(input_data)
            session_meta = self._session_meta(input_data)
            sid = params["session_id"]
            text = source_path(sid).read_text(encoding="utf-8")
            from core.story_materials import register_materials
            register = await asyncio.to_thread(register_materials, session_meta, params)
            narrative = [dict(file=r["name"], events=r["observation"]["events"]) for r in register if "observation" in r]
            if session_meta.get("media_story"):
                text = "\n".join(item["events"] for item in narrative)
                source_path(sid).write_text(text, encoding="utf-8")
            request = dict(instructions=session_meta.get("user_textbox_input", ""),
                           style=session_meta.get("style", ""), episode_seconds=session_meta.get("episode_target_duration_s"))
            if narrative and not session_meta.get("media_story"):
                request["instructions"] += "\nStory evidence from user attachments:\n" + json.dumps(narrative, ensure_ascii=False)
            image_uses = {r["name"]:r["purpose"] for r in register if r["kind"] == "image" and r["purpose"]}
            if image_uses:
                request["image_assignments"] = image_uses
            if session_meta.get("voice_references"):
                request["speaker_labels_with_voice_samples"] = list(session_meta["voice_references"])
            def ask(template, validate, **values):
                return validated_ask(self, dict(params, _cache_production_steps=True), template,
                                     validate, category="script", **values)
            if not intervention:
                self._report_progress("剧本", "正在划分原文集数", 10)
                plan = await asyncio.to_thread(plan_story, text, session_meta.get("episodes"), request, ask)
                return {"payload": dict(phase="story_plan", title=source_name, episode_plan=plan, material_register=register),
                        "requires_intervention": True, "stage_completed": False}
            saved = self._session_artifact(input_data, "script_generation")
            if not saved.get("episode_plan"):
                raise ValueError("请先生成分集方案")
            def report(index, total):
                self._report_progress("剧本", f"正在改编第 {index}/{total} 集", 5 + 90*(index-1)//total)
            episodes = await asyncio.to_thread(adapt_story, text, saved["episode_plan"], request, ask, report, intervention.get("episode_number"))
            if intervention.get("episode_number") is not None:
                by_number = {ep["episode_number"]: ep for ep in saved.get("episodes", [])}
                by_number.update((ep["episode_number"], ep) for ep in episodes)
                episodes = [by_number[n] for n in sorted(by_number)]
            payload = dict(title=source_name, session_id=sid, episode_plan=saved["episode_plan"],
                           episodes=episodes, material_register=register, asset_planning_pending=True)
            if intervention.get("episode_number") is not None and saved.get("visual_style"):
                payload["visual_style"] = saved["visual_style"]
            await self._finalize_visual_style(params, payload)
            self._save_result(payload, sid)
            return {"payload": payload, "requires_intervention": False, "stage_completed": True}

        async def run_logic():
            idea = input_data.get("idea", "")
            sid = input_data.get("session_id", "")
            params = self._merge_session_params(input_data)
            style = params.get("style", "" if params.get("video_generation_mode") == "segment" else "anime")
            llm_model = self._require_input(input_data, "llm_model")
            web_search = input_data.get("web_search", False)
            episodes = input_data.get("episodes")
            if episodes is None:
                logger.warning("[ScriptWriter] episodes missing from input_data; falling back to 4. session=%s", sid)
                episodes = 4
            try:
                episodes = max(1, int(episodes))
            except (TypeError, ValueError):
                logger.warning("[ScriptWriter] invalid episodes=%r; falling back to 4. session=%s", episodes, sid)
                episodes = 4

            from config import settings as app_settings
            from models.llm_client import LLM
            os.makedirs(app_settings.TEMP_DIR, exist_ok=True)
            llm = LLM()

            def _log_progress(pct, msg):
                self._report_progress("剧本生成", msg, pct)
                logger.info(f"[{pct}%] {msg}")

            loop = asyncio.get_running_loop()

            async def _trim_script_if_needed(script_text: str, phase: str) -> str:
                # Segment mode schedules the complete screenplay by actual speech
                # and model time. A fixed line quota can delete required beats.
                if segment_mode:
                    return script_text
                trimmed = script_text
                for attempt in range(2):
                    stats = self._script_length_stats(trimmed)
                    overlong = [item for item in stats if item.get("too_long")]
                    if not overlong:
                        return trimmed
                    logger.warning(
                        "[ScriptWriter] %s script is too long; trimming attempt=%d stats=%s",
                        phase,
                        attempt + 1,
                        stats,
                    )
                    _log_progress(12 if phase == "初稿" else 45, f"{phase}篇幅超限，正在删减到每集{self.MAX_EPISODE_LINES}行以内...")
                    trim_prompt = main_prompt("trim_script").format(
                        script_text=trimmed,
                        min_lines=self.MIN_EPISODE_LINES,
                        max_lines=self.MAX_EPISODE_LINES,
                        line_report=self._length_feedback(stats),
                    )
                    trimmed = await loop.run_in_executor(None, self._cancellable_query, llm, trim_prompt, [], llm_model, False, sid, web_search)
                    logger.info("[ScriptWriter] Trimmed %s script generated (%d chars)", phase, len(trimmed))
                return trimmed

            async def _repair_episode_count_if_needed(script_text: str, phase: str) -> str:
                repaired = script_text
                for attempt in range(2):
                    if self._episode_count_matches(repaired, episodes):
                        return repaired
                    feedback = self._episode_count_feedback(repaired, episodes)
                    logger.warning(
                        "[ScriptWriter] %s script episode count mismatch; repair attempt=%d %s",
                        phase,
                        attempt + 1,
                        feedback,
                    )
                    _log_progress(14 if phase == "初稿" else 48, f"{phase}集数不一致，正在修正为{episodes}集...")
                    repair_prompt = main_prompt("repair_episode_count").format(
                        script_text=repaired,
                        episodes=episodes,
                        episode_report=feedback,
                        min_lines=self.MIN_EPISODE_LINES,
                        max_lines=self.MAX_EPISODE_LINES,
                    )
                    repaired = await loop.run_in_executor(None, self._cancellable_query, llm, repair_prompt, [], llm_model, False, sid, web_search)
                    repaired = await _trim_script_if_needed(repaired, f"{phase}集数修复后")
                return repaired

            from core.production import batch_cache
            from core.production_media import save_record
            folder = batch_cache(input_data)
            draft = folder / "revised_script.json" if folder else None
            if draft and draft.is_file():
                full_script_text = json.loads(draft.read_text())
            else:
                # 1. Generate full script
                _log_progress(10, "正在生成完整剧本文本初稿...")
                script_brief = idea
                if segment_mode:
                    from core.production_speech import requested_speech
                    lines = requested_speech(idea)
                    if lines:
                        script_brief += "\n" + load_prompt("script", "production_spoken_lines").format(
                            lines=json.dumps(lines, ensure_ascii=False))
                prompt = main_prompt("generate_script").format(idea=script_brief, style=style, episodes=episodes)

                full_script_text = await loop.run_in_executor(None, self._cancellable_query, llm, prompt, [], llm_model, False, sid, web_search)
                logger.info(f"[ScriptWriter] Initial script generated ({len(full_script_text)} chars)")
                full_script_text = await _trim_script_if_needed(full_script_text, "初稿")
                full_script_text = await _repair_episode_count_if_needed(full_script_text, "初稿")

                _log_progress(20, "正在审阅和修订剧本...")
                full_script_text = await review_and_revise(full_script_text, script_brief, llm, llm_model, sid, web_search)
                logger.info(f"[ScriptWriter] Final script generated ({len(full_script_text)} chars)")
                full_script_text = await _trim_script_if_needed(full_script_text, "优化后")
                full_script_text = await _repair_episode_count_if_needed(full_script_text, "优化后")

                if draft:
                    save_record(draft,full_script_text)

            _log_progress(60, "最终剧本生成完成，正在提取人物/场景信息...")

            if self._merge_session_params(input_data).get("video_generation_mode") == "segment":
                from core.production import validated_ask
                def check_summary(summary):
                    if not isinstance(summary, dict) or not isinstance(summary.get("title"), str) or not summary["title"].strip():
                        raise ValueError("剧本概要缺少标题")
                    return {k:summary[k] for k in ("title", "logline", "genre", "mood")}
                meta = await asyncio.to_thread(validated_ask, self, input_data, "production_meta",
                                               check_summary, category="script", script_text=full_script_text, catalog={})
                acts = await self._production_acts(input_data, full_script_text, episodes)
                payload = dict(meta, project_id=f"proj_{sid}",session_id=sid,version=3,
                               created_at=datetime.now(timezone.utc).isoformat(),asset_planning_pending=True,
                               episodes=acts,
                               meta=dict(generation_model=llm_model,generation_prompt=idea,original_text=full_script_text))
                await self._finalize_visual_style(params, payload)
                self._save_result(payload, sid)
                return payload

            # 2. Extract meta data -> total_episodes, characters, settings
            meta_prompt = main_prompt("meta_extract").format(script_text=full_script_text, outline=full_script_text)
            meta_raw = await loop.run_in_executor(None, self._cancellable_query, llm, meta_prompt, [], llm_model, False, sid, web_search)
            meta_res = self._extract_json_from_text(meta_raw)
            meta_data = meta_res if isinstance(meta_res, dict) else {}

            all_characters = meta_data.get("characters", [])
            all_settings = meta_data.get("settings", [])
            for c in all_characters:
                c["character_id"] = c.get("character_id") or self._gen_id("char")
            for s in all_settings:
                s["setting_id"] = s.get("setting_id") or self._gen_id("set")

            asset_chars_str = json.dumps([{"name": c.get("name"), "description": c.get("description"), "role": c.get("role")} for c in all_characters], ensure_ascii=False)
            asset_sets_str = json.dumps([{"name": s.get("name"), "description": s.get("description")} for s in all_settings], ensure_ascii=False)

            # 3. 解析各集数据 - 针对新版数组输出格式进行优化
            _log_progress(80, "开始结构化全集数据...")
            
            extract_prompt = main_prompt("act_extract").format(
                script_text=full_script_text,
                episodes=episodes,
            )
            
            raw_acts = await loop.run_in_executor(None, self._cancellable_query, llm, extract_prompt, [], llm_model, False, sid, web_search)
            parsed_acts = self._extract_json_from_text(raw_acts)
            
            all_episodes = []
            if isinstance(parsed_acts, list):
                for act in parsed_acts:
                    if isinstance(act, dict):
                        all_episodes.append({
                            "episode_number": act.get("episode_number"),
                            "act_title": act.get("act_title") or str(act.get('episode_number', '')),
                            "content": act.get("content", "")
                        })

            if not all_episodes:
                logger.error(f"[ScriptWriter] Failed to parse episodes from LLM output. Raw: {raw_acts[:200]}...")
            expected_numbers = self._expected_episode_numbers(episodes)
            parsed_numbers = sorted({
                int(ep.get("episode_number"))
                for ep in all_episodes
                if isinstance(ep.get("episode_number"), int) or str(ep.get("episode_number", "")).isdigit()
            })
            if parsed_numbers != expected_numbers:
                logger.warning(
                    "[ScriptWriter] Structured episodes mismatch; expected=%s parsed=%s. Falling back to regex split.",
                    expected_numbers,
                    parsed_numbers,
                )
                fallback_episodes = self._build_episodes_from_script_text(full_script_text, episodes)
                fallback_numbers = [ep["episode_number"] for ep in fallback_episodes]
                if fallback_numbers == expected_numbers:
                    all_episodes = fallback_episodes
                else:
                    logger.error(
                        "[ScriptWriter] Regex split still mismatched; expected=%s fallback=%s. Keeping parsed output.",
                        expected_numbers,
                        fallback_numbers,
                    )
            
            final_json = {
                "project_id": f"proj_{sid}",
                "session_id": sid,
                "version": 1,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "meta": {
                    "generation_model": llm_model,
                    "generation_prompt": idea,
                    "original_text": full_script_text
                },
                "title": meta_data.get("title", "Generated Script"),
                "logline": meta_data.get("logline", ""),
                "genre": meta_data.get("genre", []),
                "mood": meta_data.get("mood", ""),
                "characters": all_characters,
                "settings": all_settings,
                "episodes": all_episodes
            }
            
            self._save_result(final_json, sid)
            _log_progress(100, "剧本结构化解析完成！")
            return final_json

        result = await run_logic()
        return {"payload": result, "requires_intervention": False, "stage_completed": True}
