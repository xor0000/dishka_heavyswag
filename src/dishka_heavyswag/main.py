__all__ = (
    "DishkaResolver",
    "FromDishka",
    "inject",
)

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps
from types import MethodType
from typing import Any

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, FromDishka
from dishka.integrations.base import (
    DependencyParser,
    default_parse_dependency,
    wrap_injection,
)

from heavyswag.middlewares import CallNext, RequestContext
from heavyswag.middlewares.base import Middleware
from heavyswag.specify import Controller, Request, Response


_request_container: ContextVar[AsyncContainer] = ContextVar(
    "dishka_heavyswag_request_container"
)


def _container_getter(
    _args: tuple[Any, ...], _kwargs: dict[str, Any]
) -> AsyncContainer:
    try:
        return _request_container.get()
    except LookupError:
        msg = (
            "No dishka container for this request — pass "
            "`HeavySwag(..., di_resolver=DishkaResolver(container))`."
        )
        raise RuntimeError(msg) from None


def inject[**P, T: Awaitable[Any]](
    func: Callable[P, T],
    *,
    parse_dependency: DependencyParser = default_parse_dependency,
) -> Callable[..., T]:
    return wrap_injection(
        func=func,
        container_getter=_container_getter,
        is_async=True,
        parse_dependency=parse_dependency,
    )


class DishkaResolver:
    """`HeavySwag(router, di_resolver=DishkaResolver(container))` —
    resolves every `FromDishka[...]` parameter of every registered
    controller and of every `@inject`-ed middleware.
    """

    __slots__ = ("_container",)

    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    def wrap_controller(
        self, controller: Controller[Any, Any, Any]
    ) -> Callable[[Request, Any], Awaitable[Any]]:
        return inject(controller)

    def wrap_middleware(self, middleware: type[Middleware]) -> Middleware:
        """The middleware is built for every request, inside its
        container — so `__init__` can take `Scope.REQUEST` dependencies
        as well as `Scope.APP` ones. Every `__init__` parameter without
        a default is resolved from the container by its annotation."""

        def parse_dependency(param: Any, hint: Any) -> DependencyKey | None:
            if param.default is not param.empty:
                return None
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                return None
            if param.annotation is param.empty:
                msg = (
                    f"{middleware.__qualname__}.__init__ parameter "
                    f"{param.name!r} has no annotation"
                )
                raise TypeError(msg)
            return default_parse_dependency(param, hint) or DependencyKey(
                hint, DEFAULT_COMPONENT
            )

        # Expose the constructor to Dishka as a bound async method so it
        # skips the receiver and compiles the lookups once at startup.
        @wraps(middleware.__init__)
        async def build_and_call(
            cls: type[Middleware],
            call_next: CallNext,
            context: RequestContext,
            /,
            **kwargs: Any,
        ) -> Response[Any]:
            return await cls(**kwargs)(call_next, context)

        return inject(
            MethodType(build_and_call, middleware),
            parse_dependency=parse_dependency,
        )

    @asynccontextmanager
    async def request_scope(self, request: Request) -> AsyncIterator[None]:
        """Opens a REQUEST-scoped container around each request and
        closes it once the response is built. The `Request` goes into
        its context, so a provider can opt into it with
        `from_context(Request, scope=Scope.REQUEST)`."""
        async with self._container({Request: request}) as request_container:
            token = _request_container.set(request_container)
            try:
                yield
            finally:
                _request_container.reset(token)
