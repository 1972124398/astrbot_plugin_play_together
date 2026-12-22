"""Durable dispatch, per-game work sessions, and atomic workshop releases."""

import asyncio
import json
import time
import uuid
from copy import copy, deepcopy

from astrbot.api import logger

from .browser_game import BrowserGame
from .games import GAMES, game_terms
from .state import save_json
from .studio_agents import DESIGNER, DIRECTOR, REVIEWER, WorkshopAgents, tool
from .studio_games import (
    BUILTIN_OPTIONS,
    Adventure,
    identifier,
    parse_definition,
    text,
    validate_definition,
)

ACTIVE = {"queued", "design", "review"}
JOB_STATES = {"queued": "排队", "design": "设计", "review": "评审", "published": "已发布",
              "failed": "失败", "done": "已调度", "skipped": "本轮无改动"}
QUEUE_LIMIT = 12
MAX_REVIEWS = 3


class Workshop:
    def __init__(self, plugin, directory):
        self.plugin = plugin
        self.path = directory / "workshop.json"
        self.data = {"schema": 1, "projects": {}, "jobs": {}, "owner": "", "last_auto": 0}
        self.overrides = {}
        self.load_error = False
        self.wake = asyncio.Event()
        self.tasks = {}
        self.runner = None
        self.agents = WorkshopAgents(plugin)
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data["schema"] != 1 or not isinstance(data["jobs"], dict):
                    raise ValueError("Unsupported workshop state")
                self.overrides = self.build_overrides(data["projects"])
                self.data = data
            except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration):
                self.load_error = True
                logger.warning("Play Together could not load workshop.json")

    @property
    def registry(self):
        return GAMES | self.overrides

    @property
    def enabled(self):
        return (not self.load_error and not self.plugin.closing and self.plugin.config.get("enabled", True)
                and self.plugin.studio_options().get("enabled") is True)

    @staticmethod
    def can_manage(event):
        return event.is_admin() and str(event.unified_msg_origin).split(":", 2)[1:2] == ["FriendMessage"]

    def ready(self):
        if self.load_error:
            raise ValueError("工坊存档读取失败，请检查 workshop.json。")
        if not self.enabled:
            raise ValueError("请在插件设置开启游戏工坊。")
        agent = getattr(self.plugin.context, "tool_loop_agent", None)
        if agent is None:
            raise ValueError("当前 AstrBot 缺少 Agent 接口。")

    def start(self):
        self.runner = asyncio.create_task(self.run(), name="play-together-workshop")

    async def stop(self):
        if self.runner:
            self.runner.cancel()
            await asyncio.gather(self.runner, return_exceptions=True)
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()

    def build_overrides(self, projects):
        registry = dict(GAMES)
        for key, project in projects.items():
            if project.get("current") is None:
                continue
            release = next(edition for edition in project["releases"] if edition["version"] == project["current"])
            definition, _ = validate_definition(key, deepcopy(release["definition"]), GAMES)
            if "html" in definition:
                game = BrowserGame(definition, release["version"])
                if key in GAMES:
                    base = GAMES[key]
                    game.aliases = tuple(game_terms(key, base))
                    game.category = base.category
            elif key in GAMES:
                game = copy(GAMES[key])
                game.workshop_settings = definition.get("settings", {})
                game.description = definition.get("description", game.description)
                if "quick_messages" in definition:
                    game.quick_messages = tuple((item["label"], item["message"]) for item in definition["quick_messages"])
            else:
                game = Adventure(definition, release["version"], legacy_resources=not release.get("resource_limits"))
            game.edition = release["version"]
            game.release_note = release["note"]
            registry[key] = game
        names = set()
        for key, game in registry.items():
            terms = game_terms(key, game)
            if terms & names:
                raise ValueError(f"{game.name} 和现有玩法的名称或别名重复")
            names.update(terms)
        return {key: game for key, game in registry.items() if GAMES.get(key) is not game}

    def commit(self, change, *, publish=False):
        data = deepcopy(self.data)
        result = change(data)
        overrides = self.build_overrides(data["projects"]) if publish else self.overrides
        save_json(self.path, data)
        self.data, self.overrides = data, overrides
        self.wake.set()
        return result

    @staticmethod
    def new_job(origin, goal, *, key="", parent="", request="", automatic=False):
        return {"id": uuid.uuid4().hex[:10], "origin": origin, "goal": goal, "key": key, "parent": parent,
                "request": request, "automatic": automatic, "state": "queued", "updated": time.time()}

    def submit(self, origin, goal, request="", *, automatic=False):
        self.ready()
        goal = text(goal)
        active = [job for job in self.data["jobs"].values() if job["state"] in ACTIVE]
        for job in self.data["jobs"].values():
            if job["origin"] == origin and not job["key"] and (
                (request and request == job["request"]) or (job in active and goal == job["goal"])
            ):
                return job["id"]
        if len(active) >= QUEUE_LIMIT:
            raise ValueError("工坊任务已满，可以先查看进度。")
        job = self.new_job(origin, goal, request=request, automatic=automatic)

        def enqueue(data):
            data["jobs"][job["id"]] = job
            if automatic:
                data["last_auto"] = time.time()
            finished = [key for key, entry in data["jobs"].items() if entry["state"] not in ACTIVE]
            parents = {entry["parent"] for entry in data["jobs"].values() if entry["state"] in ACTIVE}
            for key in finished[:-60]:
                if key not in parents:
                    data["jobs"].pop(key)

        self.commit(enqueue)
        return job["id"]

    def bind(self, origin):
        self.ready()
        self.commit(lambda data: data.update(owner=origin, last_auto=time.time()))

    def status(self, origin, reference=""):
        jobs = self.data["jobs"]
        if not reference:
            recent = [job for job in jobs.values() if job["origin"] == origin][-10:]
            if not recent:
                return "这段会话没有工坊任务。"
            return "\n".join(self.job_line(job) for job in reversed(recent))
        if reference in jobs and jobs[reference]["origin"] == origin:
            job = jobs[reference]
            children = [item for item in jobs.values() if item["parent"] == reference]
            return "\n".join(self.job_line(item) for item in [job, *children])
        project = self.data["projects"].get(reference)
        if project and project.get("releases"):
            versions = [f"v{item['version']} {item['note']}" for item in reversed(project["releases"])]
            current = project["current"]
            return f"{reference} · " + (f"当前 v{current}" if current else "使用内置版本") + "\n" + "\n".join(versions)
        return "没有找到这个工坊任务或游戏。"

    @staticmethod
    def job_line(job):
        detail = job.get("detail") or job["goal"]
        subject = job["key"] or "主调度"
        return f"{job['id']} · {subject} · {JOB_STATES[job['state']]} · {detail[:220]}"

    def check_key(self, key):
        identifier(key)
        if key not in GAMES and (not key.startswith("studio_") or key == "studio_"):
            raise ValueError("新游戏 key 需要 studio_ 前缀")

    def busy_keys(self):
        return {job["key"] for job in self.data["jobs"].values() if job["key"] and job["state"] in ACTIVE}

    def rollback(self, key, version=None):
        if self.load_error:
            raise ValueError("工坊存档读取失败，请检查 workshop.json。")
        project = self.data["projects"].get(key)
        if not project or key in self.busy_keys():
            raise ValueError("请选择有版本记录且没有进行中任务的游戏。")
        current = project["current"]
        versions = ([0] if key in GAMES else []) + [item["version"] for item in project["releases"]]
        if version is None:
            version = max((item for item in versions if item < (current or 0)), default=None)
        if version not in versions or version == (current or 0):
            raise ValueError("没有可切换的目标版本。")

        def restore(data):
            record = data["projects"][key]
            record["current"] = version or None
            record["history"] = [*record["history"], {"rollback": version}][-8:]

        self.commit(restore, publish=True)
        return f"{key} 已切换至 " + (f"v{version}。" if version else "内置版本。")

    def patch_job(self, job_id, **values):
        self.commit(lambda data: data["jobs"][job_id].update(updated=time.time(), **values))

    async def run(self):
        while not self.plugin.closing:
            self.wake.clear()
            try:
                if self.enabled:
                    self.schedule_auto()
                    self.dispatch()
            except (OSError, ValueError) as error:
                logger.warning("Play Together workshop scheduler paused (%s)", type(error).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), 15)
            except TimeoutError:
                pass

    def schedule_auto(self):
        hours = self.plugin.studio_options().get("interval_hours", 24)
        if type(hours) is not int or hours <= 0:
            return
        owner = self.data["owner"]
        if not owner or time.time() < self.data["last_auto"] + max(6, min(hours, 168)) * 3600:
            return
        if any(job["state"] in ACTIVE for job in self.data["jobs"].values()):
            return
        self.submit(owner, "巡检游戏库。依据试玩和已有版本挑一个最值得改善的方向，或设计一款差异明显的新游戏。没有合适的改动可以略过。",
                    automatic=True)

    def dispatch(self):
        active = [job for job_id, job in self.data["jobs"].items() if job_id in self.tasks]
        for job_id, job in self.data["jobs"].items():
            if job_id in self.tasks or job["state"] not in ACTIVE:
                continue
            if job["key"]:
                if sum(bool(item["key"]) for item in active) >= 2 or any(item["key"] == job["key"] for item in active):
                    continue
            elif any(not item["key"] for item in active):
                continue
            self.tasks[job_id] = asyncio.create_task(self.execute(job_id), name="play-together-workshop-" + job_id)
            self.tasks[job_id].add_done_callback(lambda done, key=job_id: self.task_done(key, done))
            active.append(job)

    def task_done(self, job_id, task):
        self.tasks.pop(job_id, None)
        if not task.cancelled() and task.exception():
            logger.warning("Play Together could not save workshop job (%s)", type(task.exception()).__name__)
        self.wake.set()

    async def execute(self, job_id):
        job = self.data["jobs"][job_id]
        try:
            if job["key"]:
                await self.maintain(job)
            else:
                await self.direct(job)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - provider errors must close out the durable task
            logger.warning("Play Together workshop job %s stopped (%s)", job_id, type(error).__name__)
            detail = str(error) if isinstance(error, ValueError) else type(error).__name__
            self.patch_job(job_id, state="failed", detail=detail[:600], candidate=None)

    async def direct(self, job):
        requested = {}

        def delegate(game_key, brief):
            self.check_key(game_key)
            brief = text(brief)
            if game_key in requested:
                raise ValueError("该游戏已在本轮分派")
            if len(requested) >= (1 if job["automatic"] else 3):
                raise ValueError("已达到本轮可分派的数量")
            requested[game_key] = brief
            return f"{game_key} 已纳入本轮计划，调度结束后入队"

        registry = self.registry
        catalog = [{"key": key, "name": registry[key].name, "description": registry[key].description,
                    "version": getattr(registry[key], "edition", 0),
                    "stats": self.plugin.state.workshop_stats.get(key, {})} for key in self.plugin.games()]
        recent = [self.job_line(item) for item in self.data["jobs"].values()
                  if item["key"] and item["state"] not in ACTIVE][-9:]
        result = await self.agents.run(
            job["origin"], "director", DIRECTOR,
            {"goal": job["goal"], "automatic": job["automatic"], "catalog": catalog,
             "in_progress": sorted(self.busy_keys()), "recent": recent},
            [tool("delegate", "把一项改动交给对应游戏的独立会话",
                  {"game_key": "现有 key，或 studio_ 开头的新 key", "brief": "可执行的目标与约束"}, delegate)],
        )

        def save(data):
            pending = [self.new_job(job["origin"], goal, key=key, parent=job["id"]) for key, goal in requested.items()]
            data["jobs"].update({entry["id"]: entry for entry in pending})
            detail = "、".join(f"{entry['key']} ({entry['id']})" for entry in pending)
            if not pending:
                detail = result or "没有分派任务。"
            data["jobs"][job["id"]].update(state="done" if pending else "skipped", detail=detail, updated=time.time())

        self.commit(save)

    def game_context(self, key):
        project = self.data["projects"].get(key, {})
        current = project.get("current")
        release = next((item for item in project.get("releases", []) if item["version"] == current), None)
        game = self.registry.get(key)
        return {"game": key, "builtin": key in GAMES, "name": game.name if game else "",
                "description": game.description if game else "", "version": current or 0,
                "definition": release["definition"] if release else None,
                "supported_settings": BUILTIN_OPTIONS.get(key, {}),
                "history": project.get("history", []),
                "stats": self.plugin.state.workshop_stats.get(key, {})}

    async def design(self, job, game, feedback):
        candidate = None

        def accept(definition, change_note):
            nonlocal candidate
            change_note = text(change_note)
            spec, report = validate_definition(job["key"], parse_definition(definition), GAMES, game["definition"])
            if spec == game["definition"]:
                raise ValueError("候选与当前版本完全相同")
            if "html" in spec or job["key"] not in GAMES:
                test_game = BrowserGame(spec, 0) if "html" in spec else Adventure(spec, 0)
                if any(game_terms(job["key"], test_game) & game_terms(key, other)
                       for key, other in self.registry.items() if key != job["key"]):
                    raise ValueError("新名称与现有名称或别名重复")
            candidate = {"definition": spec, "note": change_note, "checks": report, "resource_limits": True}
            return "已收到候选并通过规则校验：" + report

        await self.agents.run(
            job["origin"], "designer", DESIGNER,
            {**game, "brief": job["goal"], "feedback": feedback,
             "previous_candidate": job.get("candidate")},
            [tool("submit_candidate", "提交游戏定义或内置玩法的增量改动",
                  {"definition": "JSON 字符串，提交完整游戏，或仅提交内置玩法参数改动", "change_note": "面向玩家的变更说明"}, accept)],
        )
        if candidate is None:
            raise ValueError("维护 Agent 没有交付通过规则校验的候选。")
        return candidate

    async def review(self, job, game, candidate):
        review = None

        def decide(verdict, reasoning):
            nonlocal review
            if verdict not in {"approve", "revise"}:
                raise ValueError("结论为 approve 或 revise")
            review = (verdict, text(reasoning))
            return "已记录本轮评审。"

        await self.agents.run(
            job["origin"], "reviewer", REVIEWER, {**game, "brief": job["goal"], "candidate": candidate},
            [tool("review_candidate", "记录独立试玩评审结果",
                  {"verdict": "approve 或 revise", "reasoning": "推演的路径、结果和具体意见"}, decide)],
        )
        if review is None:
            raise ValueError("评审 Agent 没有留下可用结论。")
        return review

    async def maintain(self, job):
        job_id, key = job["id"], job["key"]
        self.check_key(key)
        game = self.game_context(key)
        feedback = job.get("feedback", [])
        for attempt in range(job.get("attempt", 0), MAX_REVIEWS):
            if job.get("state") == "review" and job.get("candidate"):
                candidate = job["candidate"]
            else:
                self.patch_job(job_id, state="design", detail=f"第 {attempt + 1} 轮设计")
                candidate = await self.design(job, game, feedback)
                self.patch_job(job_id, state="review", candidate=candidate, detail=f"第 {attempt + 1} 轮评审")
            verdict, reasons = await self.review(job, game, candidate)
            if verdict == "approve":
                self.publish(job, candidate, reasons)
                return
            feedback = [*feedback, reasons]
            self.patch_job(job_id, state="design", attempt=attempt + 1, detail=reasons, feedback=feedback)
            job = self.data["jobs"][job_id]
        raise ValueError("多轮评审后仍需修改：" + feedback[-1])

    def publish(self, job, candidate, reasons):
        if not self.enabled:
            raise ValueError("工坊已停用，候选暂未发布。")
        key = job["key"]

        def release(data):
            self.check_key(key)
            project = data["projects"].setdefault(key, {"current": None, "releases": [], "history": []})
            version = max((item["version"] for item in project["releases"]), default=0) + 1
            edition = {"version": version, "definition": candidate["definition"], "note": candidate["note"],
                       "checks": candidate["checks"], "review": reasons, "at": time.time(),
                       "resource_limits": candidate.get("resource_limits", False)}
            project.update(current=version, releases=[*project["releases"], edition][-6:],
                           history=[*project["history"], {"version": version, "brief": job["goal"],
                                                         "note": candidate["note"], "review": reasons}][-8:])
            data["jobs"][job["id"]].update(state="published", candidate=None, updated=time.time(),
                                          detail=f"v{version} · {candidate['note']}")

        self.commit(release, publish=True)
