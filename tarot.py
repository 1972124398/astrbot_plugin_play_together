"""An optional single-card or three-card reading with the Major Arcana."""

import json

from .divination import DIVINATION, TOPICS, FortuneGame, local_turn
from .game_api import Game

CARDS = (
    ("愚者", "启程与试探", "先用小成本试试陌生的方向，给意外留一点余地。"),
    ("魔术师", "资源与行动", "盘点手边能用的工具和能力，把其中一样真正用起来。"),
    ("女祭司", "安静与洞察", "给自己一点安静时间，辨认哪些判断有线索，哪些只是猜想。"),
    ("皇后", "滋养与创造", "找出需要时间和照顾的部分，给它稳定的生长条件。"),
    ("皇帝", "边界与秩序", "划清责任和界限，给想做的事一个可执行的结构。"),
    ("教皇", "传统与学习", "向熟悉这件事的人请教，再判断哪些做法适合自己。"),
    ("恋人", "价值与选择", "问自己最看重什么，再看不同选项能否与它保持一致。"),
    ("战车", "方向与推进", "把相互拉扯的要求排出先后，再集中力气前进。"),
    ("力量", "温和与韧性", "稳住节奏，用可以长久维持的方式面对压力。"),
    ("隐士", "独处与回看", "短暂离开喧闹，回想上一次做得顺利时有哪些条件。"),
    ("命运之轮", "周期与变化", "留意正在改变的条件，区分手里能调整的和只能等待的。"),
    ("正义", "事实与衡量", "把事实、感受和判断分别写下，再权衡每种选择。"),
    ("倒吊人", "暂停与换位", "暂缓原来的做法，试着从另一位当事人的立场看问题。"),
    ("死神", "结束与转变", "想想什么阶段已经完成，哪些东西值得带进下一阶段。"),
    ("节制", "调和与分寸", "用小幅调整尝试找到平衡，给变化时间。"),
    ("恶魔", "束缚与惯性", "辨认让自己觉得无法选择的习惯或承诺，找一个松动的地方。"),
    ("高塔", "打断与重建", "重新检查失效的假设，先稳住最重要的部分。"),
    ("星星", "希望与恢复", "看见已经有所恢复的迹象，给下一步定一个清晰的小目标。"),
    ("月亮", "不确定与辨别", "在信息不全时先少下结论，找一条可以验证的线索。"),
    ("太阳", "明朗与分享", "把已经清楚的事摆到桌面上，和合适的人分享进展。"),
    ("审判", "回顾与回应", "总结刚经历的一段过程，想想接下来愿意承担什么。"),
    ("世界", "完成与整合", "回收这一阶段的经验和成果，再决定下一段旅程的方向。"),
)
SPREADS = {"single": ("今日提示",), "three": ("现状", "阻碍", "建议")}


class TarotGame(Game):
    name = "塔罗占卜"
    aliases = ("塔罗", "塔罗牌", "占卜", "算命占卜", "算命", "fortune")
    description = "从大阿尔卡那抽牌，可选单牌或现状、阻碍、建议三牌阵。"
    icon = "✧"
    category = DIVINATION
    web_script = "games/tarot.js"
    duration = "约 1 分钟"
    legacy = FortuneGame()

    def start(self, config, rng):
        return {"deck": rng.sample(range(len(CARDS)), 6), "picked": [], "spread": "", "topic": "", "question": ""}

    def controls(self, data):
        if "casts" in data:
            return self.legacy.controls(data)
        return {"type": "custom", "concede_label": "结束占卜", "again_label": "重新抽牌"}

    def public(self, data, viewer="human"):
        if "casts" in data:
            return self.legacy.public(data, viewer)
        cards = []
        for position, (slot, reverse) in zip(SPREADS.get(data["spread"], ()), data["picked"]):
            index = data["deck"][slot]
            name, theme, interpretation = CARDS[index]
            if reverse:
                interpretation = f"可以先想想「{theme}」在哪一步卡住了，试一个容易调整的小行动。"
            cards.append({"slot": slot, "index": index, "name": name, "theme": theme,
                          "reverse": reverse, "position": position, "interpretation": interpretation})
        return {"spread": data["spread"], "slots": len(data["deck"]), "cards": cards,
                "topic": TOPICS[data["topic"]][0] if data["topic"] else "", "question": data["question"],
                "size": len(SPREADS.get(data["spread"], ())),
                "topics": [{"key": key, "label": label} for key, (label, _) in TOPICS.items()]}

    def opening(self, data):
        if "casts" in data:
            return self.legacy.opening(data)
        return local_turn("先选择牌阵，再翻开牌背。牌面可作为换个角度思考的提示。")

    def hint(self, data):
        if "casts" in data:
            return self.legacy.hint(data)
        return local_turn("单牌给一个思考方向，三牌依次对应现状、阻碍和建议。")

    def concede(self, data):
        return local_turn("这次占卜已收起。", True, "stopped")

    def describe_action(self, data, text):
        return "选择牌阵" if not data.get("spread") else "翻开一张塔罗牌"

    def advance(self, data, text, rng):
        if "casts" in data:
            return self.legacy.advance(data, text, rng)
        try:
            action = json.loads(text)
        except (ValueError, RecursionError):
            action = None
        if not isinstance(action, dict):
            return self.opening(data)
        if not data["spread"]:
            spread, topic, question = action.get("spread"), action.get("topic"), action.get("question", "")
            if (not isinstance(spread, str) or spread not in SPREADS
                    or not isinstance(topic, str) or topic not in TOPICS
                    or not isinstance(question, str) or len(question.strip()) > 120):
                return local_turn("请选择牌阵与方向，问题最多填写 120 个字。")
            data.update(spread=spread, topic=topic, question=question.strip())
            return local_turn("牌已洗好，选一张牌翻开。")
        slot, picked = action.get("slot"), data["picked"]
        if (type(slot) is not int or not 0 <= slot < len(data["deck"])
                or any(previous == slot for previous, _ in picked)
                or len(picked) >= len(SPREADS[data["spread"]])):
            return local_turn("请选择一张还没翻开的牌。")
        picked.append([slot, bool(rng.getrandbits(1))])
        view = self.public(data)
        if len(picked) < view["size"]:
            return local_turn(f"已翻开 {len(picked)} 张，再选一张。")
        summary = "、".join(card["name"] + ("逆位" if card["reverse"] else "正位") for card in view["cards"])
        return local_turn(f"牌已翻完。{summary}。", True, "tarot_finished")
