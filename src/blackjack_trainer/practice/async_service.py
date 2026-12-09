"""Stateless durable-practice operations and shared asynchronous EV evaluation."""

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from functools import partial
from random import Random
from typing import Protocol
from uuid import uuid4

from blackjack_trainer.practice.generator import GenerationMode, HandGenerator
from blackjack_trainer.practice.models import Exercise, Situation
from blackjack_trainer.practice.service import (
    AlreadyAnsweredError,
    grade_answer,
    record_feedback,
)
from blackjack_trainer.practice.state import PracticeSnapshot, validate_values
from blackjack_trainer.rules import RuleSet
from blackjack_trainer.storage.cache import EstimationCache, cache_key
from blackjack_trainer.storage.json_store import finish_io
from blackjack_trainer.storage.models import JSONValue
from blackjack_trainer.theory.strategy import Action, StrategyResult, optimal_action


class EvaluationError(RuntimeError):
    """An estimation failed; the saved exercise and its score remain unchanged."""


class AsyncEvaluator(Protocol):
    async def evaluate(self, situation: Situation, rules: RuleSet) -> StrategyResult: ...
    async def aclose(self) -> None: ...


def _decode_solution(value: object) -> StrategyResult | None:
    try:
        if (
            not isinstance(value, dict)
            or set(value) != {"values"}
            or not isinstance(value["values"], list)
        ):
            return None
        values = tuple(tuple(pair) for pair in value["values"] if isinstance(pair, list))
        if len(values) != len(value["values"]):
            return None
        validate_values(values)
        return StrategyResult(values)
    except (ValueError, TypeError):
        return None


class CachedEvaluator:
    """Keep only in-flight work in memory; completed numerical results use SQL.

    Two process workers bound CPU concurrency. Identical concurrent requests
    share one task; cancelling one user does not cancel another user's result.
    The process pool is created on the first miss, never during startup checks.
    """

    def __init__(self, cache: EstimationCache, *, workers: int = 2) -> None:
        if type(workers) is not int or workers < 1:
            raise ValueError("workers must be positive")
        self.cache = cache
        self.workers = workers
        self._pool: ProcessPoolExecutor | None = None
        self._jobs: dict[str, asyncio.Task[StrategyResult]] = {}
        self._slots = asyncio.Semaphore(workers)
        self._init_lock = asyncio.Lock()
        self._ready = False
        self._closed = False

    async def _initialize(self) -> None:
        async with self._init_lock:
            if not self._ready:
                await self.cache.initialize()
                self._ready = True

    async def evaluate(self, situation: Situation, rules: RuleSet) -> StrategyResult:
        if self._closed:
            raise EvaluationError("The evaluator is closed")
        request = {
            "player_hand": sorted(situation.player_hand),
            "dealer_upcard": situation.dealer_upcard,
        }
        key = cache_key("strategy", rules, request)
        try:
            await self._initialize()
            cached = _decode_solution(await self.cache.get("strategy", rules, request))
            if cached is not None:
                return cached
            task = self._jobs.get(key)
            if task is None:
                task = asyncio.create_task(self._calculate(situation, rules, request))
                self._jobs[key] = task

                def finished(completed: asyncio.Task[StrategyResult]) -> None:
                    if self._jobs.get(key) is completed:
                        del self._jobs[key]
                    if not completed.cancelled():
                        completed.exception()  # Retrieve failures even if every waiter cancelled.

                task.add_done_callback(finished)
            return await asyncio.shield(task)
        except Exception as error:
            raise EvaluationError("Could not calculate this exercise") from error

    async def _calculate(
        self, situation: Situation, rules: RuleSet, request: dict[str, JSONValue]
    ) -> StrategyResult:
        async with self._slots:
            cached = _decode_solution(await self.cache.get("strategy", rules, request))
            if cached is not None:
                return cached
            if self._pool is None:
                self._pool = ProcessPoolExecutor(
                    max_workers=self.workers,
                    mp_context=multiprocessing.get_context("spawn"),
                )
            pool = self._pool
            try:
                solution = await asyncio.get_running_loop().run_in_executor(
                    pool,
                    optimal_action,
                    situation.player_hand,
                    (situation.dealer_upcard,),
                    rules,
                )
            except BrokenProcessPool:
                if self._pool is pool:
                    pool.shutdown(wait=False, cancel_futures=True)
                    self._pool = None
                raise
            validate_values(solution.values)
            await self.cache.put(
                "strategy",
                rules,
                request,
                {"values": [[action, value] for action, value in solution.values]},
            )
            return solution

    async def aclose(self) -> None:
        self._closed = True
        if self._jobs:
            await asyncio.gather(*tuple(self._jobs.values()), return_exceptions=True)
        if self._pool is not None:
            pool, self._pool = self._pool, None
            await finish_io(partial(pool.shutdown, wait=True, cancel_futures=True))


class PracticeSessions:
    """Operate on data snapshots supplied by the caller; retain no user objects."""

    def __init__(self, evaluator: AsyncEvaluator) -> None:
        self.evaluator = evaluator

    async def _exercise(self, generator: HandGenerator, rules: RuleSet) -> Exercise:
        situation = generator.generate()
        solution = await self.evaluator.evaluate(situation, rules)
        validate_values(solution.values)
        return Exercise(
            uuid4().hex,
            situation,
            rules,
            tuple(action for action, _ in solution.values),
        )

    async def start(
        self, rules: RuleSet, mode: GenerationMode, *, rng: Random | None = None
    ) -> PracticeSnapshot:
        generator = HandGenerator(mode, rng)
        exercise = await self._exercise(generator, rules)
        return PracticeSnapshot(uuid4().hex, rules, generator.snapshot(), exercise)

    async def next(self, snapshot: PracticeSnapshot) -> PracticeSnapshot:
        if snapshot.feedback is None:
            raise ValueError("Answer the current exercise first")
        generator = HandGenerator.from_snapshot(snapshot.generator)
        exercise = await self._exercise(generator, snapshot.rules)
        return replace(snapshot, generator=generator.snapshot(), exercise=exercise, feedback=None)

    async def answer(self, snapshot: PracticeSnapshot, action: Action) -> PracticeSnapshot:
        if snapshot.feedback is not None:
            if action == snapshot.feedback.selected_action:
                return snapshot
            raise AlreadyAnsweredError("This exercise has already been answered")
        if action not in snapshot.exercise.legal_actions:
            raise ValueError("Select one of the exercise's legal actions")
        solution = await self.evaluator.evaluate(snapshot.exercise.situation, snapshot.rules)
        if tuple(candidate for candidate, _ in solution.values) != snapshot.exercise.legal_actions:
            raise EvaluationError("The calculation version changed; start a new session")
        feedback = grade_answer(snapshot.exercise, solution, action)
        return replace(snapshot, feedback=feedback, stats=record_feedback(snapshot.stats, feedback))
