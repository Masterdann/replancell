"""One ReplanCell episode on PlanSys2: bringup, performers, cell simulator and
supervisor. The launch shuts down when the supervisor ends the episode."""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, EmitEvent, IncludeLaunchDescription,
                            RegisterEventHandler)
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

from replancell.cell import DOMAIN_PATH

ARGS = {
    "n_parts": "4", "problem_seed": "0", "world_seed": "1", "severity": "high",
    "strategy": "threshold-5", "time_scale": "2.0", "initial_planner": "replancell",
    "output": "", "dump_dir": "",
    "max_attempts": "3", "stall_seconds": "5.0", "force_resync_at": "-1.0",
}


def generate_launch_description():
    share = get_package_share_directory("replancell_ros")
    bringup = get_package_share_directory("plansys2_bringup")
    cfg = {k: LaunchConfiguration(k) for k in ARGS}
    typed = {k: cfg[k] for k in ("severity", "strategy", "initial_planner", "output", "dump_dir")}
    from launch_ros.parameter_descriptions import ParameterValue
    typed.update({k: ParameterValue(cfg[k], value_type=int)
                  for k in ("n_parts", "problem_seed", "world_seed")})
    typed["time_scale"] = ParameterValue(cfg["time_scale"], value_type=float)
    typed["max_attempts"] = ParameterValue(cfg["max_attempts"], value_type=int)
    for k in ("stall_seconds", "force_resync_at"):
        typed[k] = ParameterValue(cfg[k], value_type=float)

    plansys2 = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(bringup, "launch", "plansys2_bringup_launch_monolithic.py")),
        launch_arguments={
            "model_file": DOMAIN_PATH,
            "params_file": os.path.join(share, "config", "plansys2_params.yaml"),
        }.items())
    performers = Node(package="replancell_performers", executable="cell_performers",
                      output="log")
    sim = Node(package="replancell_ros", executable="cell_sim", output="screen",
               parameters=[{k: typed[k] for k in ("n_parts", "problem_seed", "world_seed",
                                                  "severity", "time_scale")}])
    supervisor = Node(package="replancell_ros", executable="supervisor", output="screen",
                      parameters=[typed])
    return LaunchDescription(
        [DeclareLaunchArgument(k, default_value=v) for k, v in ARGS.items()]
        + [plansys2, performers, sim, supervisor,
           RegisterEventHandler(OnProcessExit(target_action=supervisor,
                                              on_exit=[EmitEvent(event=Shutdown())]))])
