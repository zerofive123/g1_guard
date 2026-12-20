# Third-party source

Vendored source kept verbatim, with its upstream license; ruff skips this folder.

- `unitree_sdk2_python/`: the Unitree SDK2 Python package (DDS channels, the `arm` RPC service behind
  `G1ArmActionClient`). It is deliberately **not installed** into the project environment:
  `util/unitree_sdk_helper.py` puts it on the PYTHONPATH of the gesture subprocess only
  (`component/robot_gesture/arm_action_worker.py`), so the MCP server process can't import anything able to command
  motors. Its DDS transport, cyclonedds, comes from `uv sync --extra robot`.
