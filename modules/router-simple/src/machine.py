"""router@1: choose which implementation runs a block.

Each utility has one implementation: a tool that does it natively, or a recipe that composes
it. The router finds it, and reports clearly when nothing covers a utility yet.
"""

STATUS_RANK = {"certified": 0, "stable": 1, "experimental": 2, "deprecated": 9}


class Router:
    def choose(self, block, constraints=None):
        constraints = constraints or {}
        impls = list(block["implementations"])
        pin = constraints.get("provider")
        if pin:
            pinned = [i for i in impls if i.get("machine") == pin]
            if not pinned:
                raise _error("router.pin-unavailable",
                             f"provider {pin!r} does not implement {block['id']}",
                             "fix: drop the pin, or pin one of: "
                             + ", ".join(i.get("machine", "recipe") for i in impls))
            return pinned
        impls = sorted(impls, key=lambda i: (0 if i["kind"] == "provider" else 1, STATUS_RANK.get(i.get("status"), 5)))
        if not impls:
            raise _error("router.no-implementation", f"nothing implements {block['id']} yet",
                         f"add a provider with a binding for {block['id']}@1, or a recipe")
        return impls


def _error(code, message, fix):
    exc = RuntimeError(message)
    exc.error = {"code": code, "message": message, "fix": fix.removeprefix("fix: ")}
    return exc


def create(config, deps):
    return Router()
