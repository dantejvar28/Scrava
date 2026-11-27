"""Decorator that turns a function into an event emitter.

``@notificable("event.name")`` emits ``event.name`` after the wrapped function
returns, with ``function``, ``args``, ``kwargs`` and ``result`` in the payload.
Passing ``notify=False`` at call time skips the emission; passing
``error_event="event.error"`` also emits when the wrapped function raises.
"""

from functools import wraps
import inspect

from scrava_core.events.bus import event_bus

__all__ = ["notificable"]


def notificable(event_name: str, error_event: str = None):
    def decorator(func):

        @wraps(func)
        def wrapper(*args, **kwargs):
            should_notify = kwargs.pop("notify", True)  # Permite desactivar la notificación si se pasa notify=False
            try:
                result = func(*args, **kwargs)
                if should_notify:
                    # Normaliza args posicionales a nombres de parámetros para que
                    # condiciones basadas en kwargs funcionen aunque la llamada sea posicional.
                    payload_kwargs = dict(kwargs)
                    try:
                        signature = inspect.signature(func)
                        parameter_names = list(signature.parameters.keys())
                        for index, value in enumerate(args):
                            if index >= len(parameter_names):
                                break
                            parameter_name = parameter_names[index]
                            if parameter_name not in payload_kwargs:
                                payload_kwargs[parameter_name] = value
                    except (TypeError, ValueError):
                        pass

                    event_bus.emit(event_name, {
                        "function": func.__name__,
                        "args": args,
                        "kwargs": payload_kwargs,
                        "result": result
                    })

                return result

            except Exception as e:
                if error_event:
                    event_bus.emit(error_event, {
                        "function": func.__name__,
                        "args": args,
                        "kwargs": kwargs,
                        "error": str(e)
                    })

                raise

        return wrapper

    return decorator
