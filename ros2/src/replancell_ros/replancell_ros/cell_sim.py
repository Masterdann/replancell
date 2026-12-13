"""The physical cell, as a ROS 2 node.

It owns the ground truth that PlanSys2 does not see:
  * how long each action really takes (noise, machine slowdowns),
  * when machines break down and get repaired,
  * when a part runs out in the buffer and gets restocked.

It runs the actions the performers ask for (/cell/cmd), reports their end
(/cell/done), announces world events (/cell/events) and keeps the PlanSys2
knowledge base in step with the world (machine-up, part-at ... buffer).

Time: simulated seconds run `time_scale` times faster than wall-clock seconds.
The clock starts when the supervisor publishes {"op": "begin", "t0": wall} on
/cell/control, so both nodes share the same origin.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
from std_msgs.msg import String
from plansys2_msgs.msg import Node as PNode, Param
from plansys2_msgs.srv import AddProblem, AffectNode, ClearProblemKnowledge
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
import threading

from replancell.pddl import TimedLiteral, write_problem
from replancell.planner import PlanStep
from replancell.world import PROCESS_SCHEMAS

from .common import key_of, setup, world_for

RELIABLE = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE)
LATCHED = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)


@dataclass
class Activity:
    performer: str
    key: tuple
    start: float
    end: float


class CellSim(Node):
    def __init__(self):
        super().__init__("cell_sim")
        self.n_parts = self.declare_parameter("n_parts", 4).value
        self.problem_seed = self.declare_parameter("problem_seed", 0).value
        self.world_seed = self.declare_parameter("world_seed", 1).value
        self.severity = self.declare_parameter("severity", "high").value
        self.k = float(self.declare_parameter("time_scale", 5.0).value)

        _, self.problem, self.base, init = setup(self.n_parts, self.problem_seed)
        self.world = world_for(self.problem, self.problem_seed, self.world_seed,
                               self.severity, init[1])
        self.events = list(self.world.events)
        self.get_logger().info(
            f"world {self.world_seed} ({self.severity}): "
            + ", ".join(f"{e.kind} {e.target} @{e.time:.1f}" for e in self.events
                        if e.kind in ("breakdown", "deplete"))
            + (" | slowdowns " + ", ".join(f"{m} x{f:.2f} from {t:.0f}"
                                         for m, (t, f) in self.world.slowdowns.items())
               if self.world.slowdowns else ""))

        self.t0: Optional[float] = None
        self.active: Dict[str, Activity] = {}
        self.depleted: Dict[str, float] = {}     # part -> restock time
        self.machine_down: Dict[str, float] = {}  # machine -> repair time
        # Parts physically in the buffer: they leave it when a load-agv there starts
        # (and come back if that load is cancelled before it ends).
        self.in_buffer = {o for o, t in self.problem.objects.items() if t == "part"}
        # The true state of the cell, from what physically happened (the
        # cell's "sensors"): used to resynchronise PlanSys2's knowledge if it
        # ever drifts from the world.
        self.facts = self.base.init
        self.lock = threading.RLock()

        self.done_pub = self.create_publisher(String, "/cell/done", RELIABLE)
        self.event_pub = self.create_publisher(String, "/cell/events", RELIABLE)
        self.create_subscription(String, "/cell/cmd", self.on_cmd, RELIABLE)
        self.create_subscription(String, "/cell/control", self.on_control, LATCHED)
        self.add_pred = self.create_client(AffectNode, "/problem_expert/add_problem_predicate")
        self.rm_pred = self.create_client(AffectNode, "/problem_expert/remove_problem_predicate")
        cg = ReentrantCallbackGroup()
        self.add_problem = self.create_client(AddProblem, "/problem_expert/add_problem",
                                              callback_group=cg)
        self.clear_kb = self.create_client(ClearProblemKnowledge,
                                           "/problem_expert/clear_problem_knowledge",
                                           callback_group=cg)
        self.create_timer(0.02, self.step)

    # ------------------------------------------------------------------ #
    def now(self) -> float:
        return 0.0 if self.t0 is None else (time.time() - self.t0) * self.k

    def on_control(self, msg: String) -> None:
        d = json.loads(msg.data)
        if d.get("op") == "begin":
            self.t0 = float(d["t0"])
            self.get_logger().info("episode clock started")
        elif d.get("op") == "resync":
            self.resync(d.get("id", 0))

    def on_cmd(self, msg: String) -> None:
        d = json.loads(msg.data)
        performer = d["performer"]
        if d["op"] == "cancel":
            act = self.active.pop(performer, None)
            if act:
                self.undo(act.key)
                self.get_logger().info(f"cancelled {act.key} at {self.now():.1f}")
            return
        key = key_of(d["action"], d["args"])
        now = self.now()
        if key not in self.base.by_key:
            self.finish(performer, False, f"unknown action {key}")
            return
        a = self.base.by_key[key]
        m = a.args[0]
        if m in self.machine_down and self.machine_down[m] - now < 0.5:
            del self.machine_down[m]          # PlanSys2 fired the repair a few ms early
            self.facts |= self.fact("machine-up", m)
        if a.schema in PROCESS_SCHEMAS and a.args[0] in self.machine_down:
            self.finish(performer, False, f"{a.args[0]} is down")
            return
        if a.schema == "load-agv" and a.args[2] == "buffer":
            p = a.args[1]
            if p in self.depleted and self.depleted[p] - now < 0.5:
                # PlanSys2's clock fired the restock a few ms before ours.
                del self.depleted[p]
                self.in_buffer.add(p)
                self.facts |= self.fact("part-at", p, "buffer")
            if a.args[1] not in self.in_buffer:
                self.finish(performer, False, f"{a.args[1]} is not in the buffer")
                return
            self.in_buffer.discard(a.args[1])
        dur = self.world.true_duration(self.base, PlanStep(now, a, a.duration), now)
        self.active[performer] = Activity(performer, key, now, now + dur)
        self.facts = (self.facts & ~a.del_s) | a.add_s

    def fact(self, *atom) -> int:
        i = self.base.fact_index.get(tuple(atom))
        return 0 if i is None else 1 << i

    def undo(self, key) -> None:
        a = self.base.by_key[key]
        self.facts = (self.facts & ~a.add_s) | a.del_s
        if a.schema == "load-agv" and a.args[2] == "buffer":
            self.in_buffer.add(a.args[1])

    def finish(self, performer: str, ok: bool, status: str) -> None:
        self.done_pub.publish(String(data=json.dumps(
            {"performer": performer, "success": ok, "status": status})))

    # ------------------------------------------------------------------ #
    def step(self) -> None:
        if self.t0 is None:
            return
        now = self.now()
        for p, act in list(self.active.items()):
            if act.end <= now:
                del self.active[p]
                a = self.base.by_key[act.key]
                self.facts = (self.facts & ~a.del_e) | a.add_e
                self.finish(p, True, f"{act.end - act.start:.3f}")
        while self.events and self.events[0].time <= now:
            ev = self.events.pop(0)
            self.apply(ev, now)

    def apply(self, ev, now: float) -> None:
        payload = dict(ev.payload)
        if ev.kind == "breakdown":
            self.machine_down[ev.target] = payload["repair_at"]
            self.facts &= ~self.fact("machine-up", ev.target)
            self.set_pred(False, "machine-up", ev.target)
            self.announce(payload["repair_at"] - now, ev.target, "machine-up", ev.target)
            for p, act in list(self.active.items()):
                a = self.base.by_key[act.key]
                if a.pre_a & self.base.mask([("machine-up", ev.target)]):
                    del self.active[p]
                    self.undo(act.key)
                    self.finish(p, False, f"{ev.target} broke down")
        elif ev.kind == "repair":
            # PlanSys2 applies the announced timed fact by itself: setting it
            # here too would apply it twice.
            self.machine_down.pop(ev.target, None)
            self.facts |= self.fact("machine-up", ev.target)
        elif ev.kind == "deplete":
            if ev.target in self.in_buffer:
                self.in_buffer.discard(ev.target)
                self.depleted[ev.target] = payload["restock_at"]
                self.facts &= ~self.fact("part-at", ev.target, "buffer")
                self.set_pred(False, "part-at", ev.target, "buffer")
                self.announce(payload["restock_at"] - now, ev.target, "part-at", ev.target, "buffer")
            else:
                return            # the part had already left the buffer
        elif ev.kind == "restock":
            if ev.target not in self.depleted:
                return            # already restocked early (see on_cmd)
            del self.depleted[ev.target]
            self.in_buffer.add(ev.target)     # the knowledge base gets it from the timed fact
            self.facts |= self.fact("part-at", ev.target, "buffer")
        self.get_logger().info(f"{ev.kind} {ev.target} at {now:.1f}")
        self.event_pub.publish(String(data=json.dumps(
            {"t": now, "kind": ev.kind, "target": ev.target, "payload": payload})))

    # -- PlanSys2 knowledge ----------------------------------------------- #
    def wait(self, fut, timeout=5.0):
        end = time.time() + timeout
        while not fut.done() and time.time() < end:
            time.sleep(0.005)
        return fut.result() if fut.done() else None

    def resync(self, rid) -> None:
        """Rewrite PlanSys2's knowledge with the true state of the cell and
        the repairs and restocks still to come. Called with no action running."""
        with self.lock:
            now = self.now()
            p = self.problem.copy()
            p.name = "resync"
            p.init = set(self.base.static) | set(self.base.atoms(self.facts))
            p.tils = [TimedLiteral(max(t - now, 0.05) / self.k, ("machine-up", m), True)
                      for m, t in self.machine_down.items()]
            p.tils += [TimedLiteral(max(t - now, 0.05) / self.k, ("part-at", q, "buffer"), True)
                       for q, t in self.depleted.items()]
            text = write_problem(p)
        self.wait(self.clear_kb.call_async(ClearProblemKnowledge.Request()))
        res = self.wait(self.add_problem.call_async(AddProblem.Request(problem=text)))
        ok = bool(res and res.success)
        self.get_logger().warn(f"knowledge resynchronised from the cell at {now:.1f} "
                               f"({'ok' if ok else 'FAILED'})")
        self.event_pub.publish(String(data=json.dumps(
            {"t": now, "kind": "resynced", "target": "", "payload": {"id": rid, "ok": ok}})))

    def announce(self, dt_sim: float, obj: str, name: str, *args: str) -> None:
        """Maintenance tells the knowledge base when the fact comes back: a
        timed initial literal, which PlanSys2 applies by itself when due and
        lets plans rely on. add_problem merges knowledge but replaces the goal,
        so the patch carries the goal too."""
        objs = self.problem.objects          # the goal names every part
        goal = " ".join("(" + " ".join(g) + ")" for g in sorted(self.problem.goal))
        patch = (f"(define (problem announce) (:domain replancell)\n"
                 f"(:objects {' '.join(f'{o} - {t}' for o, t in objs.items())})\n"
                 f"(:init (at {max(dt_sim, 0.05) / self.k:.3f} ({name} {' '.join(args)})))\n"
                 f"(:goal (and {goal})))")
        self.add_problem.call_async(AddProblem.Request(problem=patch))

    def _node(self, name: str, *args: str) -> PNode:
        n = PNode()
        n.node_type = PNode.PREDICATE
        n.name = name
        n.parameters = [Param(name=a) for a in args]
        return n

    def set_pred(self, value: bool, name: str, *args: str) -> None:
        cli = self.add_pred if value else self.rm_pred
        req = AffectNode.Request(node=self._node(name, *args))
        cli.call_async(req)      # fire and forget: knowledge changes are ordered per client


def main():
    rclpy.init()
    node = CellSim()
    exe = MultiThreadedExecutor(num_threads=3)
    exe.add_node(node)
    try:
        exe.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
