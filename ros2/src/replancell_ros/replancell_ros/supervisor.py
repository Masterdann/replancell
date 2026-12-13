"""Replanning supervisor on top of the PlanSys2 executor.

PlanSys2 executes the plan (behaviour tree, action performers, knowledge
updates). The supervisor decides *when* and *what* to replan, with the same
controller the discrete-event experiments use (replancell.controller):

  1. it mirrors the execution as a core `Engine`: facts from the PlanSys2
     problem expert, running and pending actions from the executor feedback;
  2. it learns machine slowdowns from the durations the cell actually took;
  3. the trigger policy (event / threshold / always) asks for a replan;
  4. the snapshot problem commits the running actions as timed initial
     literals, the ReplanCell temporal planner solves it, and the plan is
     adopted only if it is predicted better than the current one;
  5. the new plan goes to the executor *while the old one runs*: the running
     actions are its first items, so PlanSys2 keeps them going instead of
     cancelling them.

When an action fails (a machine broke down under it) PlanSys2 aborts the
plan; then every strategy has to replan, "no-replan" included: in this ROS
version "no-replan" means "replan only when execution fails".
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import Counter
from typing import Dict, List, Optional, Tuple

import rclpy
from rclpy.action import ActionClient
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from builtin_interfaces.msg import Time as TimeMsg
from std_msgs.msg import Empty, String
from plansys2_msgs.action import ExecutePlan
from plansys2_msgs.msg import ActionExecutionInfo, Plan, PlanItem
from plansys2_msgs.srv import AddProblem, GetPlan, GetProblem

from replancell.cell import DYNAMIC
from replancell.controller import STRATEGIES, Controller, ReplanRecord
from replancell.engine import Engine, Running, WorldEvent
from replancell.pddl import parse_problem, write_problem
from replancell.planner import PlanStep
from replancell.world import PROCESS_SCHEMAS

from .common import Key, key_of, setup, world_for

# Used only when the current plan cannot go on and the fast portfolio found
# nothing (e.g. a part trapped in a broken machine: the plan must wait for the
# announced repair, which the heuristic does not see).
RESCUE_PORTFOLIO = ((0.2, 40000), (0.05, 40000))

RELIABLE = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE)
LATCHED = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
EXECUTING = ActionExecutionInfo.EXECUTING
SUCCEEDED = ActionExecutionInfo.SUCCEEDED
FAILED = ActionExecutionInfo.FAILED
CANCELLED = ActionExecutionInfo.CANCELLED
NOT_EXECUTED = ActionExecutionInfo.NOT_EXECUTED


def stamp_s(t: TimeMsg) -> float:
    return t.sec + t.nanosec * 1e-9


class Supervisor(Node):
    def __init__(self):
        super().__init__("replan_supervisor")
        p = self.declare_parameter
        self.n_parts = p("n_parts", 4).value
        self.problem_seed = p("problem_seed", 0).value
        self.world_seed = p("world_seed", 1).value
        self.severity = p("severity", "high").value
        self.k = float(p("time_scale", 5.0).value)
        self.strategy = STRATEGIES[p("strategy", "threshold-5").value]
        self.backend = p("initial_planner", "replancell").value      # replancell | kairos
        self.out = p("output", "").value
        self.dump_dir = p("dump_dir", "").value
        self.max_attempts = p("max_attempts", 3).value
        self.resyncs = 0
        self.knowledge_resyncs = 0
        self.unsolvable = 0
        self.stall_s = float(p("stall_seconds", 5.0).value)
        # Test hook: force one knowledge resync at this simulated time (< 0: never).
        self.force_resync_at = float(p("force_resync_at", -1.0).value)

        self.events: "queue.Queue[dict]" = queue.Queue()
        self.feedback: List[ActionExecutionInfo] = []
        self.fb_lock = threading.Lock()
        self.result: Optional[Tuple[int, int]] = None     # (goal seq, result code)

        self.control_pub = self.create_publisher(String, "/cell/control", LATCHED)
        self.resynced = threading.Event()
        self.create_subscription(String, "/cell/events", self.on_event, RELIABLE)
        # What the cell is physically doing, performer -> action key: the
        # ground truth to check that a replacement plan took over every
        # running action.
        self.phys: Dict[str, Key] = {}
        self.create_subscription(String, "/cell/cmd", self.on_cmd, RELIABLE)
        self.create_subscription(String, "/cell/done", self.on_done, RELIABLE)
        self.add_problem = self.create_client(AddProblem, "/problem_expert/add_problem")
        self.get_problem = self.create_client(GetProblem, "/problem_expert/get_problem")
        self.get_replan_problem = self.create_client(GetProblem,
                                                     "/executor/get_replanning_problem")
        self.get_plan = self.create_client(GetPlan, "/planner/get_plan")
        self.exec_client = ActionClient(self, ExecutePlan, "/execute_plan")
        self.goal_seq = 0
        self.goal_handle = None

    def on_event(self, msg: String) -> None:
        ev = json.loads(msg.data)
        if ev["kind"] == "resynced":
            self.resynced.set()
        else:
            self.events.put(ev)

    def resync_knowledge(self) -> None:
        """Stop, and have the cell rewrite PlanSys2's knowledge with its true
        state: the executor's knowledge drifted from the world."""
        self.get_logger().warn("knowledge inconsistent with the cell: resynchronising")
        self.resyncs += 1
        self.knowledge_resyncs += 1
        self.cancel_current()
        self.resynced.clear()
        self.control_pub.publish(String(data=json.dumps({"op": "resync",
                                                         "id": self.knowledge_resyncs})))
        if not self.resynced.wait(timeout=10.0):
            self.get_logger().error("no answer to the resync request")
        time.sleep(0.2)

    def on_cmd(self, msg: String) -> None:
        d = json.loads(msg.data)
        if d["op"] == "start":
            self.phys[d["performer"]] = key_of(d["action"], d["args"])
        else:
            self.phys.pop(d["performer"], None)

    def on_done(self, msg: String) -> None:
        self.phys.pop(json.loads(msg.data)["performer"], None)

    # ------------------------------------------------------------------ #
    # ROS plumbing (the logic runs in the main thread, ROS spins in another)
    # ------------------------------------------------------------------ #
    def call(self, client, request, timeout=30.0):
        if not client.wait_for_service(timeout_sec=timeout):
            raise RuntimeError(f"service {client.srv_name} not available")
        fut = client.call_async(request)
        end = time.time() + timeout
        while not fut.done():
            if time.time() > end:
                raise RuntimeError(f"service {client.srv_name} timed out")
            time.sleep(0.002)
        return fut.result()

    def sim_now(self) -> float:
        return (time.time() - self.t0) * self.k

    def to_sim(self, t: TimeMsg) -> float:
        return (stamp_s(t) - self.t0) * self.k

    def send_plan(self, steps: List[PlanStep], running: List[Running], now: float) -> None:
        """Send a plan to the executor. Times are simulated seconds from `now`,
        scaled to wall-clock. Running actions come first, at time 0, with what
        is left of them, so PlanSys2 keeps them going."""
        plan = Plan()
        plan.stamp = self.get_clock().now().to_msg()
        items = []
        for r in running:
            left = max(r.expected_end - now, 0.1)
            items.append(PlanItem(time=0.0, action=self.item_text(r.step.action.key),
                                  duration=left / self.k))
        shift = 0.01 if running else 0.0
        for s in steps:
            items.append(PlanItem(time=max(s.start - now, 0.0) / self.k + shift,
                                  action=self.item_text(s.action.key),
                                  duration=s.duration / self.k))
        plan.items = items
        if self.dump_dir:
            os.makedirs(self.dump_dir, exist_ok=True)
            with open(os.path.join(self.dump_dir, "plans.jsonl"), "a") as fh:
                fh.write(json.dumps({"now": now, "items": [
                    [i.time, i.action, i.duration] for i in items]}) + "\n")
        self.goal_seq += 1
        seq = self.goal_seq
        goal = ExecutePlan.Goal(plan=plan)
        if not self.exec_client.wait_for_server(timeout_sec=20):
            raise RuntimeError("executor not available")

        def on_feedback(fb, seq=seq):
            if seq == self.goal_seq:
                with self.fb_lock:
                    self.feedback = list(fb.feedback.action_execution_status)

        fut = self.exec_client.send_goal_async(goal, feedback_callback=on_feedback)
        while not fut.done():
            time.sleep(0.002)
        handle = fut.result()
        if not handle.accepted:
            raise RuntimeError("executor rejected the plan")
        self.goal_handle = handle

        def on_result(f, seq=seq):
            r = f.result()
            if seq == self.goal_seq:
                with self.fb_lock:
                    self.feedback = list(r.result.action_execution_status) or self.feedback
                self.result = (seq, r.result.result)

        handle.get_result_async().add_done_callback(on_result)
        self.plan_steps = list(steps)
        self.plan_time = now

    @staticmethod
    def item_text(key: Key) -> str:
        return "(" + " ".join(key) + ")"

    # ------------------------------------------------------------------ #
    # Mirror of the execution as a core Engine
    # ------------------------------------------------------------------ #
    def problem_facts(self, text: str) -> int:
        prob = parse_problem(text)
        idx = self.base.fact_index
        return self.base.mask(a for a in prob.init if a in idx)

    def mirror(self, now: float, plan_alive: bool = True) -> Engine:
        """The execution as a core Engine, from a consistent snapshot.

        The executor's replanning problem is the state *before* the at start
        effects of the actions it is running (computed in its execution thread,
        so it is consistent). The running actions are those whose start
        happened and whose end did not; their at start effects are applied on
        top, as the core engine represents a running action."""
        facts = None
        if plan_alive:
            try:
                res = self.call(self.get_replan_problem, GetProblem.Request(), timeout=5.0)
                if res.success and res.problem:
                    facts = self.problem_facts(res.problem)
            except RuntimeError:
                facts = None
        if facts is None:          # no plan running: the knowledge base is the state
            res = self.call(self.get_problem, GetProblem.Request())
            facts = self.problem_facts(res.problem)
            plan_alive = False
        with self.fb_lock:
            fb = list(self.feedback)
        running: List[Running] = []
        started = Counter()
        for info in fb:
            key = key_of(info.action, info.arguments)
            began = stamp_s(info.start_happening_stamp) > 0 or info.status != NOT_EXECUTED
            if began:
                started[key] += 1
            if not plan_alive or key not in self.base.by_key:
                continue
            if stamp_s(info.start_happening_stamp) > 0 and stamp_s(info.end_happening_stamp) == 0:
                a = self.base.by_key[key]
                # Stale feedback guard: a running action's start must be
                # applicable in the state before the running starts.
                if facts & a.pre_s != a.pre_s:
                    continue
                facts = (facts & ~a.del_s) | a.add_s
                start = self.to_sim(info.start_happening_stamp)
                step = PlanStep(start, a, a.duration)
                exp = self.ctl.expected(step, start)
                running.append(Running(step, start, start + exp, start + exp))
        pending = []
        for s in self.plan_steps:
            if started[s.action.key] > 0:
                started[s.action.key] -= 1
            else:
                pending.append(s)
        eng = Engine(self.base, facts, now, pending, [],
                     self.ctl.expected, self.ctl.expected, running)
        eng.depleted = set(self.depleted)
        return eng

    # ------------------------------------------------------------------ #
    def run(self) -> dict:
        self.domain, self.problem, self.base, init = setup(self.n_parts, self.problem_seed)
        nominal = init[1]
        self.ctl = Controller(self.domain, self.problem, self.base, self.strategy)
        self.ctl.reference_ms = nominal
        self.ctl.dump_dir = self.dump_dir or None
        self.depleted: set = set()
        world = world_for(self.problem, self.problem_seed, self.world_seed, self.severity, nominal)

        res = self.call(self.add_problem, AddProblem.Request(problem=write_problem(self.problem)))
        if not res.success:
            raise RuntimeError(f"add_problem failed: {res.error_info}")

        if self.backend == "kairos":
            t = time.perf_counter()
            r = self.call(self.get_plan, GetPlan.Request(
                domain=open(self._domain_path()).read(), problem=write_problem(self.problem)),
                timeout=120)
            if not r.success:
                raise RuntimeError(f"kairos: {r.error_info}")
            steps = [PlanStep(i.time, self.base.by_key[tuple(i.action.strip("()").split())],
                              i.duration) for i in r.plan.items]
            init_secs = time.perf_counter() - t
            self.ctl.reference_ms = max(s.start + s.duration for s in steps)
        else:
            steps = [PlanStep(t, self.base.by_key[k], d) for t, k, d in init[0]]
            init_secs = init[2]
        planned_ms = max(s.start + s.duration for s in steps)

        self.t0 = time.time()
        self.control_pub.publish(String(data=json.dumps({"op": "begin", "t0": self.t0})))
        self.send_plan(steps, [], 0.0)
        self.get_logger().info(
            f"plan sent: {len(steps)} actions, planned makespan {planned_ms:.1f}s "
            f"(strategy {self.strategy.name}, x{self.k:g} speed)")

        records: List[ReplanRecord] = []
        seen_end: Dict[str, float] = {}         # action id -> sim end, to detect new ends
        trace: Dict[str, dict] = {}
        failures = 0
        last_sig, last_progress = None, time.time()
        horizon = nominal * 6.0
        finished = False
        while self.sim_now() < horizon:
            time.sleep(0.05)
            now = self.sim_now()
            ended_new, deviation = [], False
            with self.fb_lock:
                fb = list(self.feedback)
            for info in fb:
                aid = f"{self.goal_seq}:{info.action_full_name}"
                key = key_of(info.action, info.arguments)
                if info.status in (EXECUTING, SUCCEEDED, FAILED, CANCELLED) and \
                        stamp_s(info.start_stamp) > 0:
                    tr = trace.setdefault(aid, {"key": list(key), "plan": self.goal_seq,
                                                "start": round(self.to_sim(info.start_stamp), 3)})
                    if info.status != EXECUTING:
                        tr["end"] = round(self.to_sim(info.status_stamp), 3)
                        tr["status"] = {SUCCEEDED: "done", FAILED: "failed",
                                        CANCELLED: "cancelled"}[info.status]
                if info.status in (SUCCEEDED, FAILED) and aid not in seen_end:
                    end = self.to_sim(info.status_stamp)
                    seen_end[aid] = end
                    ended_new.append((key, info.status))
                    if info.status == SUCCEEDED and key in self.base.by_key:
                        a = self.base.by_key[key]
                        start = self.to_sim(info.start_stamp)
                        if a.schema in PROCESS_SCHEMAS:
                            ratio = (end - start) / a.duration
                            m = a.args[0]
                            self.ctl.factor[m] = 0.5 * self.ctl.factor.get(m, 1.0) + 0.5 * ratio
                        exp_end = start + self.ctl.expected(PlanStep(start, a, a.duration), start)
                        if abs(end - exp_end) > self.strategy.tol:
                            deviation = True
            world_new = []
            while not self.events.empty():
                ev = self.events.get()
                world_new.append(ev)
                if ev["kind"] == "breakdown":
                    self.ctl.known.append(WorldEvent(ev["payload"]["repair_at"], "repair",
                                                     ev["target"]))
                elif ev["kind"] == "deplete":
                    self.depleted.add(ev["target"])
                    self.ctl.known.append(WorldEvent(ev["payload"]["restock_at"], "restock",
                                                     ev["target"]))
                elif ev["kind"] == "restock":
                    self.depleted.discard(ev["target"])
            self.ctl.known = [e for e in self.ctl.known if e.time > now]

            if self.result is not None and self.result[0] == self.goal_seq:
                code = self.result[1]
                if code == ExecutePlan.Result.SUCCESS:
                    finished = True
                    break
                # The plan failed (an action failed, or a requirement broke).
                failures += 1
                self.result = None
                time.sleep(0.2)          # let the executor restore the knowledge
                rec = self.replan(self.sim_now(), "failure", plan_alive=False)
                if not rec.adopted:
                    self.resync_knowledge()
                    rec = self.replan(self.sim_now(), "failure+resync", plan_alive=False)
                records.append(rec)
                if not rec.adopted:
                    self.get_logger().error("no plan after a failure: giving up")
                    break
                continue

            if 0 <= self.force_resync_at <= now:
                self.force_resync_at = -1.0
                self.resync_knowledge()
                rec = self.replan(self.sim_now(), "forced-resync", plan_alive=False)
                records.append(rec)
                continue

            # Watchdog: nothing executes, nothing changes and no repair or
            # restock is awaited, yet the plan is not over. The executor is
            # waiting for something that will not happen: stop and replan.
            sig = (self.goal_seq, tuple(sorted(int(i.status) for i in fb)))
            if sig != last_sig:
                last_sig, last_progress = sig, time.time()
            elif (time.time() - last_progress > self.stall_s and not self.ctl.known
                  and not any(i.status == EXECUTING for i in fb)):
                self.get_logger().warn("no progress: stop and replan")
                self.resyncs += 1
                self.cancel_current()
                rec = self.replan(self.sim_now(), "stall", plan_alive=False)
                if not rec.adopted:
                    self.resync_knowledge()
                    rec = self.replan(self.sim_now(), "stall+resync", plan_alive=False)
                records.append(rec)
                last_progress = time.time()
                if not rec.adopted:
                    self.get_logger().error("no plan after a stall: giving up")
                    break
                continue

            if self.strategy.mode == "none" or not (ended_new or world_new):
                continue
            reason = None
            hard = any(ev["kind"] in ("breakdown", "deplete") for ev in world_new)
            if self.strategy.mode == "event" and hard:
                reason = "event"
            elif self.strategy.mode == "always" and (hard or deviation):
                reason = "event" if hard else "deviation"
            elif self.strategy.mode == "threshold":
                eng = self.mirror(now)
                ok, ms = self.ctl.predict(eng)
                if not ok or ms > self.ctl.reference_ms * (1 + self.strategy.tau):
                    reason = "threshold"
            if reason:
                rec = self.replan(now, reason, plan_alive=True)
                records.append(rec)
                self.unsolvable = 0 if rec.new_ms < float("inf") else self.unsolvable + 1
                if self.unsolvable >= 2:
                    # Two snapshots in a row with no plan at all: the knowledge
                    # base no longer describes a reachable state of the cell.
                    self.unsolvable = 0
                    self.resync_knowledge()
                    rec = self.replan(self.sim_now(), reason + "+resync", plan_alive=False)
                    records.append(rec)
                    if not rec.adopted:
                        self.get_logger().error("no plan after a resync: giving up")
                        break

        makespan = max([t.get("end", 0.0) for t in trace.values()] + [0.0])
        result = {
            "problem_seed": self.problem_seed, "world_seed": self.world_seed,
            "severity": self.severity, "strategy": self.strategy.name,
            "initial_planner": self.backend, "time_scale": self.k,
            "success": int(finished), "makespan": round(makespan, 3),
            "nominal": round(nominal, 3), "planned": round(planned_ms, 3),
            "initial_latency": round(init_secs, 3),
            "overhead": round(makespan / nominal - 1.0, 5),
            "failures": failures, "resyncs": self.resyncs,
            "knowledge_resyncs": self.knowledge_resyncs,
            "replan_calls": len(records),
            "replans_adopted": sum(r.adopted for r in records),
            "latency_mean": round(sum(r.latency for r in records) / len(records), 4)
            if records else 0.0,
            "replans": [r.__dict__ for r in records],
            "trace": sorted(trace.values(), key=lambda t: t["start"]),
            "events": [e.__dict__ for e in world.events],
        }
        self.get_logger().info(
            f"episode {'done' if finished else 'NOT finished'}: makespan {makespan:.1f}s "
            f"(nominal {nominal:.1f}), {len(records)} replans, "
            f"{result['replans_adopted']} adopted, {failures} failures")
        if self.out:
            os.makedirs(os.path.dirname(os.path.abspath(self.out)), exist_ok=True)
            with open(self.out, "a") as fh:
                fh.write(json.dumps(result) + "\n")
        return result

    def _domain_path(self) -> str:
        from replancell.cell import DOMAIN_PATH
        return DOMAIN_PATH

    def debug_dump(self, now: float, tag: str, extra: dict) -> None:
        if not self.dump_dir:
            return
        os.makedirs(self.dump_dir, exist_ok=True)
        with self.fb_lock:
            fb = list(self.feedback)
        d = {"now": now, "tag": tag, "feedback": [
            {"id": i.action_full_name, "action": i.action, "args": list(i.arguments),
             "status": int(i.status), "start": self.to_sim(i.start_stamp),
             "status_t": self.to_sim(i.status_stamp)} for i in fb]}
        d.update(extra)
        with open(os.path.join(self.dump_dir, "debug.jsonl"), "a") as fh:
            fh.write(json.dumps(d, default=str) + "\n")

    def took_over(self, committed: List[Running], wait: float = 1.0) -> bool:
        """The new plan took over the running actions: each one it carries at
        time 0 shows as executing (or already done) in its feedback, and every
        action the cell physically runs is one of them."""
        want = Counter(r.step.action.key for r in committed)
        end = time.time() + wait
        while time.time() < end:
            time.sleep(0.05)
            with self.fb_lock:
                fb = list(self.feedback)
            if not fb:
                continue
            live = Counter(key_of(i.action, i.arguments) for i in fb
                           if i.status in (EXECUTING, SUCCEEDED))
            executing = Counter(key_of(i.action, i.arguments) for i in fb
                                if i.status == EXECUTING)
            if not (want - live) and not (Counter(self.phys.values()) - executing):
                return True
        return False

    def cancel_current(self) -> None:
        handle = self.goal_handle
        self.goal_seq += 1               # results of the cancelled goal are ignored
        if handle is not None:
            fut = handle.cancel_goal_async()
            end = time.time() + 5.0
            while not fut.done() and time.time() < end:
                time.sleep(0.01)
        end = time.time() + 5.0          # wait until the cell has stopped
        while self.phys and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.2)

    @staticmethod
    def same_state(a: Engine, b: Engine) -> bool:
        return a.facts == b.facts and Counter(r.step.action.key for r in a.running) == \
            Counter(r.step.action.key for r in b.running)

    def replan(self, now: float, reason: str, plan_alive: bool) -> ReplanRecord:
        """Plan from a snapshot; if the cell moved on while the planner was
        thinking (an action started or ended), the plan is stale: plan again
        from the new snapshot, at most `max_attempts` times."""
        latency, attempts = 0.0, 0
        while True:
            attempts += 1
            eng = self.mirror(now, plan_alive)
            alive = plan_alive and bool(eng.running or eng.pending)
            self.debug_dump(now, reason, {
                "facts": sorted(map(list, self.base.atoms(eng.facts))),
                "running": [list(r.step.action.key) for r in eng.running],
                "pending": [[s.start, list(s.action.key)] for s in eng.pending]})
            cur_ok, cur_ms = self.ctl.predict(eng) if alive else (False, float("inf"))
            rec = self.ctl.replan(eng, reason, cur_ok, cur_ms)
            if not rec.adopted and not cur_ok:
                # Nothing to fall back on: search harder before giving up.
                latency += rec.latency
                rec = self.ctl.replan(eng, reason, cur_ok, cur_ms, portfolio=RESCUE_PORTFOLIO)
            latency += rec.latency
            if not rec.adopted or not plan_alive:
                break
            later = self.mirror(self.sim_now(), plan_alive)
            if self.same_state(eng, later):
                break
            if attempts >= self.max_attempts:
                # The cell keeps moving faster than we plan: stop and replan.
                self.get_logger().warn("snapshot keeps changing: stop and replan")
                self.resyncs += 1
                self.cancel_current()
                rec2 = self.replan(self.sim_now(), reason + "+stop", plan_alive=False)
                rec2.latency += latency
                return rec2
            now = later.now
        rec.latency = latency
        rec.reason = reason if attempts == 1 else f"{reason}+{attempts - 1}stale"
        if rec.adopted:
            self.send_plan(eng.pending, eng.running, now)
            if eng.running and not self.took_over(eng.running):
                # An action started in the old plan between the last snapshot
                # and the arrival of the new one: the executor would wait for
                # its start again. Stop, let PlanSys2 take back the starts,
                # and plan from that stable state.
                self.get_logger().warn("replacement plan missed a running action: resync")
                self.resyncs += 1
                self.cancel_current()
                rec2 = self.replan(self.sim_now(), reason + "+resync", plan_alive=False)
                rec.latency += rec2.latency
                rec.reason = rec2.reason
                rec.adopted = rec2.adopted
                return rec
        self.get_logger().info(
            f"t={now:.1f} replan ({rec.reason}): {'adopted' if rec.adopted else 'kept'} "
            f"predicted {rec.old_ms:.1f} -> {rec.new_ms:.1f}s in {latency:.2f}s")
        return rec

def main():
    rclpy.init()
    node = Supervisor()
    exe = MultiThreadedExecutor(num_threads=4)
    exe.add_node(node)
    spin = threading.Thread(target=exe.spin, daemon=True)
    spin.start()
    try:
        node.run()
    except KeyboardInterrupt:
        pass
    finally:
        exe.shutdown()
        node.destroy_node()
        rclpy.try_shutdown()
