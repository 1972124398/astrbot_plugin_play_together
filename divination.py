"""Three-coin casts, stored from the bottom line upward."""

import json

from .game_api import Game, GameCategory, Turn

DIVINATION = GameCategory("divination", "传统占卜", 40)
DIVINATION_KEYS = ("coin_cast", "fortune")
TOPICS = {
    "general": ("综合", "回到这件事，先区分已经确定的事实和你还想求证的判断。"),
    "relationships": ("感情与人际", "想想有哪些感受可以直接说清，哪些想法仍需向对方确认。"),
    "work": ("事业与合作", "把下一步拆成一个能试的小行动，并明确什么时候回顾结果。"),
    "study": ("学业与成长", "选一个能练习或请教的具体问题，用反馈调整方法。"),
    "life": ("生活与选择", "比较各个选项的实际代价，先挑一个容易回头的小步骤。"),
}
LINE_NAMES = {6: "老阴", 7: "少阳", 8: "少阴", 9: "老阳"}
TRIGRAMS = ("乾", "兑", "离", "震", "巽", "坎", "艮", "坤")
# Rows are upper trigrams, columns lower. Both follow TRIGRAMS.
HEXAGRAM_NUMBERS = (
    (1, 10, 13, 25, 44, 6, 33, 12),
    (43, 58, 49, 17, 28, 47, 31, 45),
    (14, 38, 30, 21, 50, 64, 56, 35),
    (34, 54, 55, 51, 32, 40, 62, 16),
    (9, 61, 37, 42, 57, 59, 53, 20),
    (5, 60, 63, 3, 48, 29, 39, 8),
    (26, 41, 22, 27, 18, 4, 52, 23),
    (11, 19, 36, 24, 46, 7, 15, 2),
)
# King Wen order. The short interpretations are contemporary prompts.
HEXAGRAMS = (
    ("乾", "主动与持久", "认准一件值得做的事，用稳定的行动积累进展。"),
    ("坤", "承接与配合", "先理解各方需要，再选一个能承接全局的角色。"),
    ("屯", "起步有阻", "允许开头杂乱，优先搭好可重复的小步骤。"),
    ("蒙", "求教与启发", "承认信息有限，带着具体问题向有经验的人请教。"),
    ("需", "准备与等待", "把等待用来准备，设一个重新判断的时间。"),
    ("讼", "争议与边界", "先说清彼此的诉求和边界，避免把分歧拖成消耗。"),
    ("师", "组织与纪律", "明确责任和规则，让行动有可以依靠的秩序。"),
    ("比", "结伴与互助", "留心互相信任的基础，选择能彼此承担的合作。"),
    ("小畜", "小步蓄力", "把零散资源集中到一件可推进的小事上。"),
    ("履", "审慎前行", "弄清规则和边界，先用低风险的一步试路。"),
    ("泰", "沟通与通达", "趁沟通顺畅时协调预期，把已有进展落实下来。"),
    ("否", "阻隔与自守", "找出沟通停滞的原因，先守住能控制的范围。"),
    ("同人", "求同与结伴", "从共同目标开始，给不同立场留出表达空间。"),
    ("大有", "丰足与分配", "盘点已经拥有的资源，分清怎样运用才有长期价值。"),
    ("谦", "自省与留余", "给别人的经验留位置，也如实说明自己的长处。"),
    ("豫", "鼓舞与张弛", "把一时的热情变成计划，留意节奏是否可持续。"),
    ("随", "顺势与选择", "观察局势怎样在变，思考什么值得跟随。"),
    ("蛊", "整顿旧问题", "先追到反复出现的问题源头，再决定修哪一处。"),
    ("临", "接近与照看", "到事情发生的地方看看，听听实际参与者怎么说。"),
    ("观", "观察与反思", "换一个角度观察细节，暂缓给人或事下结论。"),
    ("噬嗑", "排除阻碍", "把核心障碍讲清楚，用透明的规则处理它。"),
    ("贲", "表达与修饰", "让形式服务内容，检查有无被包装遮住的问题。"),
    ("剥", "剥落与止损", "分清哪些已经失效，留下能支撑下一步的基础。"),
    ("复", "回转与重启", "从一个可验证的改变开始，逐步恢复节奏。"),
    ("无妄", "自然与诚实", "依据眼前可核实的事实行动，给偶然留出空间。"),
    ("大畜", "积累与节制", "先练稳能力和资源，等条件齐备再扩大动作。"),
    ("颐", "滋养与取舍", "检查什么在滋养你，什么正在悄悄耗费注意力。"),
    ("大过", "负荷与支撑", "找出承压最大的一环，考虑减负或增加支持。"),
    ("坎", "险阻与守常", "把困难拆成几段，先规划最容易出错的一段。"),
    ("离", "看清与依托", "把依赖条件说清，先照亮误解最多的地方。"),
    ("咸", "感应与相互影响", "察觉双方怎么影响彼此，留出真诚回应的时间。"),
    ("恒", "持久与一致", "选一项可以长期维持的约定或习惯。"),
    ("遁", "退一步调整", "先退出无效消耗，留出观察和重新选择的余地。"),
    ("大壮", "力量与分寸", "使用已有优势时，留意边界和承受力。"),
    ("晋", "进展与显现", "让已做成的事得到看见，积累具体反馈。"),
    ("明夷", "收敛与保护", "形势不明时先保全重要目标，慎选表达时机。"),
    ("家人", "职责与日常", "明确日常分工，用兑现小约定来维护信任。"),
    ("睽", "差异与沟通", "承认彼此视角不同，先找到可以一起做的小事。"),
    ("蹇", "受阻与借力", "绕开当前卡点，考虑由谁提供经验或支援。"),
    ("解", "化解与松绑", "在压力缓下来后，简化流程并处理遗留事项。"),
    ("损", "减法与取舍", "主动减少次要负担，把时间还给最重要的事。"),
    ("益", "增长与互惠", "把能带来共同收益的投入优先做成。"),
    ("夬", "决断与明示", "需要取舍时把理由和边界说清，给执行留步骤。"),
    ("姤", "偶遇与辨别", "对突发机会保持好奇，也核实它是否符合长远目标。"),
    ("萃", "聚合与共识", "先确认聚在一起的目的，再分配共同资源。"),
    ("升", "稳步向上", "把远目标切成台阶，先把站得稳的一阶做好。"),
    ("困", "受限与坚持", "辨认真正的限制，集中精力做还能做的一部分。"),
    ("井", "基础与共享", "回头维护长期依赖的设施、规则或关系。"),
    ("革", "变革与时机", "说明为什么要变，先试一个能检验效果的新做法。"),
    ("鼎", "更新与成形", "把更新后的做法沉淀成可以交接和复用的流程。"),
    ("震", "突变与定神", "先稳住节奏，弄清发生了什么，再回应冲击。"),
    ("艮", "知止与界限", "确定何处适合暂停，把注意力放回当下能做的事。"),
    ("渐", "循序与扎根", "上一阶段站稳之后，再考虑推进下一步。"),
    ("归妹", "次序与角色", "看清位置、时机与预期，检查安排是否彼此合适。"),
    ("丰", "充盛与适度", "趁资源充足时整理重点，并为变化保留余量。"),
    ("旅", "暂居与适应", "身处陌生环境时，先观察习惯和规则。"),
    ("巽", "柔入与反复", "用小而持续的沟通影响局势，定期检查反馈。"),
    ("兑", "喜悦与交流", "让交流保持坦诚，留意表面和气背后的真实需要。"),
    ("涣", "疏散与重新聚焦", "把积压的分歧逐一说开，再找回共同的目标。"),
    ("节", "限度与节律", "给时间和精力设个现实的上限，并为调整留口子。"),
    ("中孚", "诚信与互信", "把承诺做得具体且可兑现，给信任以事实支撑。"),
    ("小过", "小处审慎", "先修正细节中的偏差，等反馈明确再扩大行动。"),
    ("既济", "完成后的维护", "事情做成后也检查收尾、交接和可能回来的问题。"),
    ("未济", "未完与准备", "离完成越近，越要检查最后一段的条件和风险。"),
)


def hexagram(yang):
    def trigram(lines):
        return 7 - sum(line << (2 - index) for index, line in enumerate(lines))

    lower, upper = trigram(yang[:3]), trigram(yang[3:])
    number = HEXAGRAM_NUMBERS[upper][lower]
    name, theme, guidance = HEXAGRAMS[number - 1]
    return {"number": number, "name": name, "upper": TRIGRAMS[upper], "lower": TRIGRAMS[lower],
            "theme": theme, "guidance": guidance}


def cast_result(casts):
    lines = []
    for coins in casts:
        value = sum(coins)
        lines.append({"coins": list(coins), "value": value, "name": LINE_NAMES[value],
                      "yang": value % 2 == 1, "moving": value in {6, 9}})
    view = {"lines": lines}
    if len(lines) == 6:
        moving = [index for index, line in enumerate(lines, 1) if line["moving"]]
        view.update(primary=hexagram([line["yang"] for line in lines]), moving=moving,
                    changed=hexagram([line["yang"] ^ line["moving"] for line in lines]) if moving else None)
    return view


def random_cast(rng):
    return [rng.choice((2, 3)) for _ in range(3)]


def local_turn(facts, finished=False, outcome=""):
    return Turn(facts, "curious", finished, outcome, generated=True)


class ThreeCoinGame(Game):
    name = "三钱起卦"
    aliases = {"三枚铜钱", "三钱法", "起卦", "问卦", "一事一卦"}
    description = "掷三枚铜钱或录入实掷，逐爻画出本卦与变卦。"
    icon = "☰"
    web_script = "games/divination.js"
    duration = "1–3 分钟"
    category = DIVINATION
    mode = "coins"

    def start(self, config, rng):
        return {"casts": []}

    def controls(self, data):
        return {"type": "custom", "concede_label": "结束起卦", "again_label": "再起一卦"}

    def public(self, data, viewer="human"):
        return {"mode": self.mode, **cast_result(data["casts"])}

    def opening(self, data):
        return local_turn("一次掷三枚，六次成卦。可以模拟掷钱，也可以录入实掷的结果。")

    def hint(self, data):
        return local_turn("每掷一次加一爻，按初爻到上爻的顺序从下往上排。6 为老阴，9 为老阳，两者都是动爻。")

    def concede(self, data):
        return local_turn("这次先收起。想重新起卦时可以再来。", True, "stopped")

    def describe_action(self, data, text):
        return "记录一次掷钱"

    def finish(self, data):
        view = cast_result(data["casts"])
        primary, changed = view["primary"], view["changed"]
        facts = f"六爻已成，本卦为{primary['name']}。"
        if changed:
            positions = "、".join(str(index) for index in view["moving"])
            facts += f"第 {positions} 爻动，变卦为{changed['name']}。"
        else:
            facts += "这一卦无动爻。"
        return local_turn(facts, True, "divination_finished")

    def advance(self, data, text, rng):
        if len(data["casts"]) >= 6:
            return self.finish(data)
        if text == "cast":
            coins = random_cast(rng)
        else:
            try:
                coins = json.loads(text)
            except ValueError:
                coins = None
            if not isinstance(coins, list) or len(coins) != 3 or any(type(value) is not int or value not in (2, 3) for value in coins):
                return local_turn("请选择掷钱，或录入三枚铜钱的正反面。")
        data["casts"].append(coins)
        count = len(data["casts"])
        if count == 6:
            return self.finish(data)
        return local_turn(f"第 {count} 爻为{LINE_NAMES[sum(coins)]}。还剩 {6 - count} 爻。")


class FortuneGame(ThreeCoinGame):
    name = "算命占卜"
    aliases = {"占卜", "算命", "问卦", "一事一卦"}
    description = "带着一个问题一次成卦，查看卦象主题和对应的思考提示。"
    icon = "☯"
    duration = "约 1 分钟"
    mode = "fortune"

    def controls(self, data):
        return {**super().controls(data), "concede_label": "结束占卜", "again_label": "再问一卦"}

    def public(self, data, viewer="human"):
        view = super().public(data, viewer)
        view["topics"] = [{"key": key, "label": value[0]} for key, value in TOPICS.items()]
        if "question" in data:
            label, reflection = TOPICS[data["topic"]]
            view.update(question=data["question"], topic=label, reflection=reflection)
        return view

    def opening(self, data):
        return local_turn("选一个方向，可以写下一个想梳理的问题，然后一次掷出六爻。")

    def hint(self, data):
        return local_turn("可以把问题写成“这件事我应该先关注什么？”，用卦象换个角度想一想。")

    def describe_action(self, data, text):
        return "问卦"

    def advance(self, data, text, rng):
        try:
            form = json.loads(text)
        except ValueError:
            form = None
        if not isinstance(form, dict):
            return local_turn("请在占卜表单选好方向，再点击起卦。")
        question, topic = form.get("question", ""), form.get("topic")
        if not isinstance(question, str) or len(question.strip()) > 120 or not isinstance(topic, str) or topic not in TOPICS:
            return local_turn("请选择占卜方向，问题最多填写 120 个字。")
        if len(data["casts"]) < 6:
            data.update(question=question.strip(), topic=topic, casts=[random_cast(rng) for _ in range(6)])
        return self.finish(data)
