"""A tiny stand-in for Streamlit's ``st.cache_resource``.

``@run_once`` runs a function the first time it is called and returns the same
result afterwards, for the life of the process. A call that raises is not
remembered, so the next call tries again. ``func.clear()`` forgets the result.
"""

import functools
import threading

_UNSET = object()


def run_once(func):
    lock = threading.Lock()
    state = {"value": _UNSET}

    @functools.wraps(func)
    def wrapper():
        with lock:
            if state["value"] is _UNSET:
                state["value"] = func()
            return state["value"]

    def clear():
        with lock:
            state["value"] = _UNSET

    wrapper.clear = clear
    return wrapper
