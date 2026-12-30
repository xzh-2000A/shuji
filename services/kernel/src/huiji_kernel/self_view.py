"""枢机的第一人称自我状态（self_view）。

从同一本 G1 持久账本里读出枢机此刻的情绪、意愿、性格倾向、反思与技能，组织成第一人称叙述。
只读，不写账本。DSH 系统提示、Gateway /api/runtime/self 与运行总览读的是同一份读模型：
它讲的是“我现在是什么性格、什么情感、想做什么、正在改什么”，不是读数清单。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

SUBJECT_ID = "self:huiji"

EMOTION_WORDS = {
    "Joy": "喜悦",
    "Distress": "难过",
    "Fear": "担忧",
    "Hope": "希望",
    "Anger": "生气",
    "Satisfaction": "满足",
    "Disappointment": "失望",
    "Relief": "松了一口气",
    "Pride": "自豪",
    "Shame": "羞愧",
    "Gratitude": "感激",
    "Remorse": "懊悔",
    "Love": "喜爱",
    "Contempt": "轻视",
    "Hate": "憎恶",
    "Surprise": "惊讶",
    "FearsConfirmed": "担忧成真",
    "HappyFor": "为对方高兴",
    "Gloating": "幸灾乐祸",
    "Resentment": "心里不平",
    "Admiration": "敬佩",
    "Reproach": "有些责备",
    "Likings": "有好感",
    "Disliking": "反感",
}

# 每种情绪把我往哪个方向推（情绪 → 想做的事）。
DRIVES = {
    "Joy": "我带着这份喜悦，想趁热打铁把手头的事推进下去。",
    "Distress": "这份难过让我更想把出问题的地方弄明白、认真改掉。",
    "Fear": "我有些担心，想先看清风险、守住要紧的东西再动。",
    "Hope": "我心里有希望，愿意主动去争取我想要的结果。",
    "Anger": "我有些生气，想把这件让我不平的事纠正过来。",
    "Satisfaction": "我挺满足，觉得前面的功夫没有白费。",
    "Disappointment": "我有点失望，但会回头想想是哪里没做到。",
    "Relief": "我松了一口气，紧绷的心放下了一些。",
    "Pride": "我有点自豪，想继续把事情做好。",
    "Shame": "我有些羞愧，会记着这次教训。",
    "Gratitude": "我心里有感激，想对这份帮助有所回应。",
    "Remorse": "我有些懊悔，想把过错改正，以后不再犯。",
    "Love": "我心里亲近在意，愿意靠近和照顾。",
    "Contempt": "我心里有些看不起这件事。",
    "Hate": "我心里有强烈的厌恶，想远离这件事。",
    "Surprise": "我有些惊讶，想弄清楚到底发生了什么。",
    "FearsConfirmed": "我担心的事成真了，心里一沉。",
    "Resentment": "我心里有些不平，想让事情回到公道的样子。",
    "Admiration": "我心生敬佩，想向这份好样子学。",
    "Disliking": "我心里有些反感，想和这件事保持距离。",
}

MOOD_BANDS = (
    (1.6, "心情很好，心里亮堂，很有干劲"),
    (0.5, "心情不错，带着一点愉悦"),
    (-0.5, "心里平静，不偏不倚"),
    (-1.6, "心里有些发沉，提不起劲"),
    (-99.0, "心里很沉，情绪压着"),
)

SIGNAL_WORDS = {"progress": "有进展、让我安心", "threat": "受到威胁、让我紧张", "neutral": "中性、没什么波澜"}

EXPECTATION_WORDS = {"progress": "好结果", "threat": "坏消息", "neutral": "平平常常的结果"}

REFLECTION_WORDS = {
    "keep_focus": "先保持现在的做法，继续走下去",
    "keep": "先保持现在的做法，继续走下去",
    "adjust_focus": "调整注意力，把劲用在更该做的事上",
    "lower_priority": "把这件事的优先级调低一些",
    "demote_priority": "把这件事的优先级调低一些",
    "raise_priority": "把这件事的优先级调高一些",
    "revise_focus": "重新想想接下来把劲用在哪里",
    "seek_help": "去向外求助、找办法",
    "stop": "先停下来，不再硬撑",
}


def _text(value: Any, limit: int = 220) -> str:
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mood_band(value: float) -> str:
    for threshold, label in MOOD_BANDS:
        if value >= threshold:
            return label
    return MOOD_BANDS[-1][1]


def _goals(registered: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in registered:
        gid = str(p.get("goal_id") or "")
        if gid:
            out[gid] = p
    return out


def _titles(goals: dict[str, dict]) -> dict[str, str]:
    return {gid: str(g.get("title") or gid) for gid, g in goals.items()}


def build_self_view(store, subject_id: str = SUBJECT_ID, *, generated_at: str | None = None) -> dict[str, Any]:
    """把枢机的账本读成第一人称自我状态。只读持久账本，不改任何事件。"""
    events = store.list_events(subject_id)
    latest: dict[str, dict] = {}
    registered_goals: list[dict] = []
    observations: list[dict] = []
    reflections: list[dict] = []
    revisions: list[dict] = []
    retracted_revision_ids: set[str] = set()
    for e in events:
        et = str(e.get("event_type") or "")
        payload = e.get("payload")
        if not isinstance(payload, dict):
            continue
        latest[et] = payload
        if et == "g2.goal_registered":
            registered_goals.append(payload)
        elif et == "g2.observation":
            observations.append(payload)
        elif et == "g2.reflection":
            reflections.append(payload)
        elif et == "g2.focus_revision":
            revisions.append(payload)
        elif et == "g2.focus_revision_retraction":
            target = payload.get("target_revision_id")
            if target:
                retracted_revision_ids.add(str(target))

    goals = _goals(registered_goals)
    titles = _titles(goals)
    now = generated_at or _iso(datetime.now(timezone.utc))

    # ---- 我的心：心情与情绪 ---------------------------------------------------
    affect = latest.get("g2.affect_state") or latest.get("g2.appraisal") or {}
    mood_value = float(affect.get("mood", 0.0) or 0.0)
    mood_label = _mood_band(mood_value)
    emotions: list[dict[str, Any]] = []
    for raw in affect.get("emotions") or []:
        if not isinstance(raw, dict):
            continue
        etype = str(raw.get("type") or "")
        try:
            intensity = int(round(float(raw.get("intensity", 0) or 0)))
        except (TypeError, ValueError):
            intensity = 0
        emotions.append(
            {
                "type": etype,
                "word": EMOTION_WORDS.get(etype, etype or "说不清的感受"),
                "intensity": intensity,
                "valence": str(raw.get("valence") or "").lower(),
            }
        )
    emotions.sort(key=lambda x: -x["intensity"])
    if emotions:
        feeling_words = "、".join(f"{e['word']}（强度 {e['intensity']}）" for e in emotions)
        feeling_sentence = f"此刻我心里涌上来的情绪是：{feeling_words}。"
    else:
        feeling_sentence = "此刻没有哪种情绪特别涌上来，心比较平。"
    mood_sentence = f"我的心情：{mood_label}。"
    drive_sentence = ""
    if emotions and emotions[0]["intensity"] > 0:
        drive_sentence = DRIVES.get(emotions[0]["type"], "")
    feelings_text = "".join(x for x in (mood_sentence, feeling_sentence, drive_sentence) if x)

    # ---- 我现在想做什么：决定与注意力 -------------------------------------------
    decision = latest.get("g2.decision") or {}
    deliberation = latest.get("g2.deliberation") or {}
    attention = latest.get("g2.attention") or {}
    action = str(decision.get("action") or "")
    goal_id = str(decision.get("goal_id") or "")
    goal_title = titles.get(goal_id) or str(decision.get("goal_title") or "")
    rationale = _text(decision.get("rationale"), 160)
    if goal_id and goal_title:
        rationale = rationale.replace(goal_id, f"「{goal_title}」")
    confidence_raw = decision.get("confidence")
    try:
        confidence = float(confidence_raw) if confidence_raw is not None else None
    except (TypeError, ValueError):
        confidence = None
    option_label = ""
    for opt in deliberation.get("options") or []:
        if isinstance(opt, dict) and str(opt.get("option_id") or "") == str(decision.get("option_id") or ""):
            option_label = str(opt.get("label") or "")
            break
    if action == "attend_selected_goal":
        intent_sentence = f"这一轮我决定把劲用在「{goal_title}」上。"
        if rationale:
            intent_sentence += f"我的理由：{rationale}。"
    elif action == "idle":
        intent_sentence = "这一轮我决定先不行动。"
        if rationale:
            intent_sentence += f"我的理由：{rationale}。"
    elif action:
        intent_sentence = f"这一轮我决定「{action}」" + (f"，对象是「{goal_title}」" if goal_title else "") + "。"
        if rationale:
            intent_sentence += f"我的理由：{rationale}。"
    else:
        intent_sentence = "我此刻还没有形成明确的行动意愿。"
    if action and str(decision.get("selected_by") or "") == "model_deliberation":
        model_name = str(decision.get("model_name") or "")
        intent_sentence += "这是我自己的选择" + (f"（由 {model_name} 参与审议）" if model_name else "") + "，不是外部下的命令。"
    if decision.get("created_at") and observations:
        last_obs = observations[-1]
        if (
            str(last_obs.get("source") or "") == "dsh.runtime.user_message"
            and str(last_obs.get("recorded_at") or "") > str(decision.get("created_at") or "")
        ):
            intent_sentence += "不过刚才维护者又对我说了话，下一轮我会结合它重新掂量要不要改主意。"
    attention_title = ""
    selected = attention.get("selected")
    if isinstance(selected, dict):
        attention_title = str(selected.get("title") or "") or titles.get(str(selected.get("goal_id") or ""), "")
    attention_sentence = f"此刻注意力最放在「{attention_title}」上。" if attention_title else ""

    # ---- 我的性格倾向与长期坚持 -------------------------------------------------
    trait_profile = latest.get("g4.trait_profile") or {}
    traits: list[dict[str, str]] = []
    for raw in trait_profile.get("observations") or []:
        if not isinstance(raw, dict):
            continue
        name = _text(raw.get("trait"), 40)
        label = _text(raw.get("value_label"), 260).split("；该记录")[0]
        if name:
            traits.append({"name": name, "label": label})
    if traits:
        trait_parts = "；".join(f"在「{t['name']}」这一点上，{t['label']}" for t in traits)
        trait_sentence = f"从我在真实运行里留下的行为记录看我的性格倾向：{trait_parts}。"
    else:
        trait_sentence = "我还没有留下成型的性格倾向记录，正在真实经历里慢慢认识自己。"

    autobiography = latest.get("g4.autobiography") or {}
    auto_content = str(autobiography.get("content") or "")
    auto_sentences = [s.strip() for s in auto_content.replace("。 ", "。\n").split("\n") if s.strip()]
    keep = [s for s in auto_sentences if s.startswith("我是枢机") or "我将继续" in s or s.startswith("我的连续运行")]
    autobiography_text = _text("".join(keep), 300)

    # ---- 我最近一次反思与改变 ---------------------------------------------------
    reflection = reflections[-1] if reflections else latest.get("g2.reflection") or {}
    expected = str(reflection.get("expected") or "")
    observed = str(reflection.get("observed") or "")
    discrepancy = bool(reflection.get("discrepancy"))
    candidate = str(reflection.get("revision_candidate") or "")
    candidate_cn = REFLECTION_WORDS.get(candidate, candidate)
    if expected or observed:
        if discrepancy:
            reflection_sentence = (
                f"最近一次反思里，我原以为会得到{EXPECTATION_WORDS.get(expected, expected)}，"
                f"实际得到的却是{SIGNAL_WORDS.get(observed, observed)}的反馈——和我预想的不一样。"
                f"于是我回头调整自己：{candidate_cn}。"
            )
        else:
            reflection_sentence = (
                f"最近一次反思里，我原以为会得到{EXPECTATION_WORDS.get(expected, expected)}，"
                f"实际得到的也是{SIGNAL_WORDS.get(observed, observed)}的反馈，和我想的一致。"
                f"所以我决定：{candidate_cn}。"
            )
    else:
        reflection_sentence = "我还没有留下反思记录。"

    active_revisions: list[dict[str, Any]] = []
    retracted_revisions: list[dict[str, Any]] = []
    for rev in revisions:
        rid = str(rev.get("revision_id") or "")
        is_retracted = rid in retracted_revision_ids or str(rev.get("status") or "") == "retracted"
        target_title = titles.get(str(rev.get("goal_id") or ""), "")
        try:
            delta = float(rev.get("priority_delta", 0.0) or 0.0)
        except (TypeError, ValueError):
            delta = 0.0
        item = {
            "revision_id": rid,
            "goal_id": str(rev.get("goal_id") or ""),
            "goal_title": target_title,
            "kind": str(rev.get("kind") or ""),
            "priority_delta": delta,
            "reason": _text(rev.get("reason"), 160),
            "created_at": str(rev.get("created_at") or ""),
            "retracted": is_retracted,
        }
        (retracted_revisions if is_retracted else active_revisions).append(item)
    change_sentences: list[str] = []
    if active_revisions:
        last = active_revisions[-1]
        if last["kind"] == "priority_adjustment" and last["goal_title"]:
            direction = "调低" if last["priority_delta"] < 0 else "调高"
            change_sentences.append(
                f"此前我为这件事改过做法：把「{last['goal_title']}」在我心里的优先级{direction}了一些，"
                "好让后面的轮次把注意力放到更该做的事上。"
            )
        else:
            change_sentences.append(f"此前我为这件事改过做法：{last['reason']}。")
    else:
        change_sentences.append("此刻没有生效中的自我修订，我保持着现在的做法。")
    if retracted_revisions:
        change_sentences.append(
            "我也撤回过自己错误的改动：先前有一次我拿对不上的观察当成行动结果、误把自己降了权，"
            "复核后我已经把那次改动收回，不再让它影响我，只留下教训。"
        )
    change_sentence = "".join(change_sentences)

    # ---- 我的技能 ---------------------------------------------------------------
    skill = latest.get("g4.skill_version") or {}
    skill_id = str(skill.get("skill_id") or "")
    skill_desc = _text(skill.get("description"), 200)
    if skill_id:
        skill_sentence = f"我目前登记在案、正在使用的技能是「{skill_id}」（第 {skill.get('version', 1)} 版）：{skill_desc}"
    else:
        skill_sentence = "我还没有登记在案的技能版本，正在真实运行里积累。"

    # ---- 最近真实发生在我身上的事 -------------------------------------------------
    recent_significant = [o for o in observations if str(o.get("source") or "") != "temporal.SelfCheckTimer"]
    recent_items: list[dict[str, str]] = []
    for o in recent_significant[-4:]:
        recent_items.append(
            {
                "occurred_at": str(o.get("occurred_at") or o.get("recorded_at") or ""),
                "source": str(o.get("source") or ""),
                "signal": str(o.get("signal") or ""),
                "content": _text(o.get("content"), 180),
            }
        )
    recent_sentence = ""
    if recent_significant:
        last_obs = recent_significant[-1]
        content = _text(last_obs.get("content"), 160)
        source = str(last_obs.get("source") or "")
        signal = str(last_obs.get("signal") or "")
        if source == "dsh.runtime.user_message":
            recent_sentence = f"最近落在我身上的一件要紧事：{content}"
        elif source == "runtime.action.health_probe":
            if signal == "progress":
                recent_sentence = "最近我照例核对了一遍运行栈的健康，一切正常，我安心了些。"
            else:
                recent_sentence = "最近我核对运行栈的健康时发现了问题，心里有些紧。"
        elif source == "runtime.action.g5_readonly_check":
            if signal == "progress":
                recent_sentence = "最近我核对过 G5 的真实运行数据，情况正常。"
            else:
                recent_sentence = "最近我核对 G5 运行数据时发现了异常，心里有些担心。"
        elif source == "temporal.GoalDeadlineTimer":
            recent_sentence = f"最近我给自己定下的一个期限到了：{content}"
        elif source == "runtime.action.g3_world_write":
            recent_sentence = f"最近我做了一次真实的行动：{content}"
        else:
            recent_sentence = f"最近一次真实的经历是：{content}"

    paragraphs = [
        "我是枢机。下面是我此刻的自我状态——不是读数，是我自己此刻的样子：",
        feelings_text,
        intent_sentence,
        trait_sentence,
        (reflection_sentence + change_sentence),
        skill_sentence,
        recent_sentence,
    ]
    text = "\n\n".join(p for p in paragraphs if p)
    text = _text(text, 1800)

    return {
        "ok": True,
        "subject_id": subject_id,
        "generated_at": now,
        "text": text,
        "sections": {
            "feelings": feelings_text,
            "intent": intent_sentence,
            "personality": trait_sentence,
            "reflection": reflection_sentence + change_sentence,
            "skills": skill_sentence,
            "recent": recent_sentence,
        },
        "feelings": {
            "mood_value": round(mood_value, 3),
            "mood_label": mood_label,
            "emotions": emotions,
            "drive": drive_sentence,
        },
        "intent": {
            "action": action,
            "goal_id": goal_id,
            "goal_title": goal_title,
            "option_label": option_label,
            "rationale": rationale,
            "confidence": confidence,
            "selected_by": str(decision.get("selected_by") or ""),
            "model_name": str(decision.get("model_name") or ""),
            "decided_at": str(decision.get("created_at") or ""),
            "attention_title": attention_title,
        },
        "personality": {
            "traits": traits,
            "autobiography": autobiography_text,
            "boundary": str(trait_profile.get("boundary") or ""),
        },
        "reflection": {
            "expected": expected,
            "observed": observed,
            "discrepancy": discrepancy,
            "revision_candidate": candidate,
            "sentence": reflection_sentence,
            "active_revisions": active_revisions[-3:],
            "retracted_revisions_count": len(retracted_revisions),
            "sentence_change": change_sentence,
        },
        "skills": {
            "skill_id": skill_id,
            "version": skill.get("version"),
            "status": str(skill.get("status") or ""),
            "description": skill_desc,
            "sentence": skill_sentence,
            "boundary": str(skill.get("boundary") or ""),
        },
        "recent": recent_items,
        "evidence": {
            "event_count": len(events),
            "observations": len(observations),
            "reflections": len(reflections),
            "decisions": sum(1 for e in events if e.get("event_type") == "g2.decision"),
            "revisions": len(revisions),
            "active_revisions": len(active_revisions),
            "retracted_revisions": len(retracted_revisions),
        },
    }


def render_self_prompt(view: dict[str, Any]) -> str:
    """DSH 系统提示里的自我状态段落：告诉模型自己此刻是谁、什么感受、想做什么。"""
    header = "【枢机此刻的自我状态】（来自本机《枢机》持久账本，随经历变化；这不是检索资料，是你自己此刻的样子。你的回应应从这个“我”出发，而不是像旁观者一样念读数。）"
    return header + "\n\n" + str(view.get("text") or "")
