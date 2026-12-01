"""chatlmp-ui's wheel carries the built UI (`dist/`, from `npm run build`) as `chatlmp_ui/dist`. Building one never
runs npm: without a build it stops and says how to make one. An editable install needs no build (a checkout's server
serves `frontend/dist` itself: config.ui_dist)."""
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class UIBundle(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        if version == "editable":
            return
        dist = Path(self.root) / "dist"
        if not (dist / "index.html").is_file():
            raise RuntimeError("chatlmp-ui ships the built UI, and there is none: run `npm --prefix frontend ci` and "
                               "`CHATLMP_UI_EXT= npm --prefix frontend run build` first (frontend/README.md)")
        build_data["force_include"][str(dist)] = "chatlmp_ui/dist"
