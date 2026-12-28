"""「隔离区与演练」各接口的统一挂载点：main.py 只挂这一处，具体逻辑在各 *_api.py 与 shared/ 新文件里。"""
from __future__ import annotations

from typing import Any

from poc_pharma import demo_api, exit_drill_api
from poc_pharma.attack_drill_api import router as _attack
from poc_pharma.channel_trial_api import router as _chan_trial
from poc_pharma.cost_estimate_api import router as _cost
from poc_pharma.file_scan_api import router as _file_scan
from poc_pharma.flow_trial_api import router as _flow_trial
from poc_pharma.mcp_sources_api import router as _mcp_sources
from poc_pharma.preview_api import router as _preview
from poc_pharma.rule_sim_api import router as _rule_sim
from poc_pharma.trial_api import router as _trial
from poc_pharma.view_as_api import router as _view_as

_demo = demo_api.router
_exit = exit_drill_api.router

routes: list[Any] = [*_file_scan.routes, *_demo.routes, *_rule_sim.routes, *_trial.routes, *_view_as.routes,
                     *_cost.routes, *_preview.routes, *_chan_trial.routes, *_exit.routes,
                     *_attack.routes, *_mcp_sources.routes, *_flow_trial.routes]

__all__ = ["routes"]
