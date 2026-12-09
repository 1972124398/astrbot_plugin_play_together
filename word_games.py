"""Server-side rules for idiom chaining and picture guessing."""

import re

from .game_api import Game, GameCategory, Turn
from .idioms import BY_FIRST, PICTURES, PICTURE_BY_ANSWER, WORDS

WORD_GAMES = GameCategory("word", "文字益智", 15)
WORD_KEYS = ("idiom_chain", "idiom_picture")
OPENERS = ("一心一意", "心想事成", "海阔天空", "天长地久", "妙笔生花", "水落石出", "一帆风顺")
HANS = re.compile(r"[\u3400-\u9fff]{4}")


def idiom(text):
    return text.strip().strip("「」『』“”\"《》。，！!？?").strip()


def local_turn(facts, *, outcome=""):
    return Turn(facts, finished=bool(outcome), outcome=outcome, generated=True)


def replies(first, used):
    return [word for word in BY_FIRST.get(first, ()) if word not in used]


class IdiomChain(Game):
    name = "成语接龙"
    aliases = ("四字接龙", "成语龙", "idiom chain")
    description = "伙伴出题，你用尾字接一个成语。双方交替，已用成语不能再接。"
    icon = "接"
    category = WORD_GAMES
    web_script = "games/idiom-chain.js"
    duration = "2–5 分钟"

    def start(self, config, rng):
        return {"chain": [rng.choice(OPENERS)], "rounds": 0}

    def public(self, data, viewer="human"):
        return {"chain": data["chain"], "turns": data["rounds"], "required": data["chain"][-1][-1]}

    def controls(self, data):
        return {"type": "text", "placeholder": f"输入以「{data['chain'][-1][-1]}」开头的成语",
                "submit": "接上", "again_label": "再接一局", "max_length": 12}

    def opening(self, data):
        word = data["chain"][-1]
        return local_turn(f"我先出「{word}」。请接一个以「{word[-1]}」开头的四字成语。")

    def advance(self, data, text, rng):
        chain = data["chain"]
        word = idiom(text)
        start = chain[-1][-1]
        if not HANS.fullmatch(word):
            return local_turn("请填一个四字成语。")
        if word[0] != start:
            return local_turn(f"这一步从「{start}」开始。再试一个？")
        if word in chain:
            return local_turn(f"「{word}」已经接过了。换一个试试。")
        if word not in WORDS:
            return local_turn("本局词库没有收录这个词。可以换一个，或从「更多」查看提示。")
        chain.append(word)
        data["rounds"] += 1
        used = set(chain)
        choices = replies(word[-1], used)
        if not choices:
            return local_turn(f"你接了「{word}」！词库里没有可接的词了，这局你赢。", outcome="user_won")
        # Prefer responses that give the player another viable turn.
        playable = [candidate for candidate in choices if replies(candidate[-1], used | {candidate})]
        response = rng.choice(playable or choices)
        chain.append(response)
        if not playable:
            return local_turn(f"我接「{response}」，词库里没有未用过的词可继续了。这局收在这里。", outcome="draw")
        if data["rounds"] >= 10:
            return local_turn(f"我接「{response}」。一起接完十轮，这局挑战完成！", outcome="chain_complete")
        return local_turn(f"我接「{response}」。轮到你从「{response[-1]}」接。")

    def hint(self, data):
        choices = replies(data["chain"][-1][-1], set(data["chain"]))
        word = next((item for item in choices if replies(item[-1], {*data["chain"], item})), choices[0] if choices else "")
        return local_turn(f"可以试试「{word}」。" if word else "本局词库里没有可用的接法了。")


class IdiomPicture(Game):
    name = "看图猜成语"
    aliases = ("猜成语", "图猜成语", "成语猜图", "idiom picture")
    description = "用图像模型生成题图，猜一个四字成语。可查看释义和首字。"
    icon = "图"
    category = WORD_GAMES
    web_script = "games/idiom-picture.js"
    duration = "1–3 分钟"

    def start(self, config, rng):
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        choices = [picture for picture in PICTURES if picture.answer != previous_view.get("answer")]
        return {"answer": rng.choice(choices).answer, "left": 5, "hints": 0, "revealed": False, "guesses": []}

    def controls(self, data):
        return {"type": "text", "placeholder": "输入四字成语", "submit": "猜一下",
                "concede_label": "揭晓答案", "again_label": "换道题", "max_length": 12}

    def public(self, data, viewer="human"):
        picture = PICTURE_BY_ANSWER[data["answer"]]
        view = {"chances_left": data["left"], "guesses": data["guesses"]}
        if data["hints"] > 0 or data["revealed"]:
            view["hint"] = picture.hint
        if data["hints"] > 1 and not data["revealed"]:
            view["first"] = picture.answer[0]
        if data["revealed"]:
            view["answer"] = picture.answer
        return view

    def opening(self, data):
        return local_turn("看图猜一个四字成语。答错最多扣五次机会，也可以在「更多」里看提示。")

    def advance(self, data, text, rng):
        guess = idiom(text)
        if not HANS.fullmatch(guess):
            return local_turn("请输入四个汉字。这次不扣机会。")
        if guess in data["guesses"]:
            return local_turn("刚才猜过这个成语了。换一个试试。")
        data["guesses"].append(guess)
        if guess == data["answer"]:
            data["revealed"] = True
            return local_turn(f"猜对了！答案就是「{guess}」。", outcome="user_won")
        data["left"] -= 1
        if data["left"] <= 0:
            return self.concede(data)
        return local_turn(f"还差一点，还有 {data['left']} 次机会。")

    def hint(self, data):
        picture = PICTURE_BY_ANSWER[data["answer"]]
        data["hints"] = min(data["hints"] + 1, 2)
        return local_turn(picture.hint if data["hints"] == 1 else f"这个成语以「{picture.answer[0]}」开头。")

    def concede(self, data):
        data["revealed"] = True
        answer = data["answer"]
        return local_turn(f"答案是「{answer}」。{PICTURE_BY_ANSWER[answer].hint}", outcome="bot_won")

    @staticmethod
    def illustration_prompt(data):
        scene = PICTURE_BY_ANSWER[data["answer"]].scene
        return ("为一道看图猜词题画单幅插画。画面简洁，关键物件和动作清晰，适合手机上看。"
                f"画面：{scene}画面内不要出现文字、题目、字母、书法、印章、水印或台词。")
