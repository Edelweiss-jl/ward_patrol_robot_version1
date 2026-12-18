"""Keep map definitions usable without installing the editable engine's backend."""

try:
    import pybullet as bullet
except ModuleNotFoundError as exc:
    if exc.name != "pybullet":
        raise

    class _MissingBullet:
        def __getattr__(self, name):
            raise ModuleNotFoundError(
                "使用 editable 引擎或物理仿真需要 PyBullet。请运行 "
                r".\venv\Scripts\python.exe -m pip install -r requirements/requirements_web.txt numpy==1.26.4"
            )

    bullet = _MissingBullet()
