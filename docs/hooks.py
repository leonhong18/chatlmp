"""MkDocs build hook: the product name lives in one place (`packages/solver/src/chatlmp/brand.py`), so the site name
is read from there rather than hard-coded in `mkdocs.yml`. A rename only ever touches `brand.py`.
"""
from chatlmp.brand import DISPLAY_NAME


def on_config(config, **kwargs):
    config["site_name"] = DISPLAY_NAME
    return config
