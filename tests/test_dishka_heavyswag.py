from collections.abc import AsyncIterator
from typing import Any, NamedTuple

import pytest
from dishka import (
    Provider,
    Scope,
    from_context,
    make_async_container,
    provide,
)
from dishka_heavyswag import DishkaResolver, FromDishka, inject

from heavyswag import HeavyRouter, HeavySwag, run_app, run_test
from heavyswag.middlewares import CallNext, RequestContext
from heavyswag.specify import Query, Request, Response


class Counter:
    def __init__(self) -> None:
        self.calls = 0


class CustomInteractor:
    def __init__(self, counter: Counter, request: Request) -> None:
        self._counter = counter
        self._request = request

    async def __call__(self) -> None:
        self._counter.calls += 1


class Greeter:
    def greet(self, name: str) -> str:
        return f"hi, {name}"


class RequestLog:
    """One per request — what the middlewares wrote is what the
    controller reads, so both have to get the same container."""

    def __init__(self) -> None:
        self.entries: list[str] = []


class AppProvider(Provider):
    request = from_context(Request, scope=Scope.REQUEST)
    counter = provide(Counter, scope=Scope.APP)
    interactor = provide(CustomInteractor, scope=Scope.REQUEST)
    greeter = provide(Greeter, scope=Scope.REQUEST)
    log = provide(RequestLog, scope=Scope.REQUEST)


@inject
async def function_middleware(
    call_next: CallNext,
    context: RequestContext,
    log: FromDishka[RequestLog],
) -> Response[Any]:
    log.entries.append("function")
    return await call_next(context)


class ClassMiddleware:
    def __init__(self, label: str) -> None:
        self._label = label

    @inject
    async def __call__(
        self,
        call_next: CallNext,
        context: RequestContext,
        log: FromDishka[RequestLog],
    ) -> Response[Any]:
        log.entries.append(self._label)
        return await call_next(context)


class NameDTO(NamedTuple):
    name: Query[str]


class Empty(NamedTuple):
    pass


def _router() -> HeavyRouter:
    router = HeavyRouter("/")

    @router.get("/run")
    async def run(
        _: Request,
        __: Empty,
        interactor: FromDishka[CustomInteractor],
        counter: FromDishka[Counter],
    ) -> int:
        await interactor()
        return counter.calls

    @router.get("/greet")
    async def greet(
        _: Request, dto: NameDTO, greeter: FromDishka[Greeter]
    ) -> str:
        return greeter.greet(dto.name)

    @router.get("/log")
    async def read_log(
        _: Request, __: Empty, log: FromDishka[RequestLog]
    ) -> str:
        return ",".join(log.entries)

    @router.get("/plain")
    async def plain(_: Request, __: Empty) -> str:
        return "plain"

    return router


@pytest.mark.asyncio
async def test_dishka_resolver_injects_dependencies() -> None:
    container = make_async_container(AppProvider())
    app = HeavySwag(_router(), di_resolver=DishkaResolver(container))

    async with run_test(app) as client:
        first = await client.get("/run")
        second = await client.get("/run")
        greeting = await client.get("/greet", params={"name": "bob"})
        plain = await client.get("/plain")

    await container.close()

    assert first.status_code == 200  # noqa: PLR2004
    assert first.json() == 1
    assert second.json() == 2  # noqa: PLR2004
    assert greeting.text == "hi, bob"
    assert plain.text == "plain"


@pytest.mark.asyncio
async def test_request_scope_closes_on_success_and_error() -> None:
    closed: list[RequestLog] = []

    async def provide_log() -> AsyncIterator[RequestLog]:
        log = RequestLog()
        try:
            yield log
        finally:
            closed.append(log)

    provider = Provider(scope=Scope.REQUEST)
    provider.provide(provide_log)
    container = make_async_container(provider)
    router = _router()

    @router.get("/fail")
    async def fail(_: Request, __: Empty, log: FromDishka[RequestLog]) -> str:
        log.entries.append("fail")
        raise ValueError("controller failed")

    app = HeavySwag(
        router,
        middlewares=[function_middleware],
        di_resolver=DishkaResolver(container),
    )
    try:
        async with run_test(app) as client:
            failure = await client.get("/fail")
            assert failure.status_code == 500
            assert [log.entries for log in closed] == [["function", "fail"]]

            success = await client.get("/log")
            assert success.text == "function"
            assert [log.entries for log in closed] == [
                ["function", "fail"],
                ["function"],
            ]
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_inject_without_resolver_fails_the_request() -> None:
    app = HeavySwag(_router(), middlewares=[function_middleware])

    async with run_test(app) as client:
        response = await client.get("/plain")

    assert response.status_code == 500  # noqa: PLR2004


@pytest.mark.asyncio
async def test_inject_into_function_and_class_middlewares() -> None:
    container = make_async_container(AppProvider())
    app = HeavySwag(
        _router(),
        middlewares=[function_middleware, ClassMiddleware("class")],
        di_resolver=DishkaResolver(container),
    )

    async with run_test(app) as client:
        first = await client.get("/log")
        second = await client.get("/log")

    await container.close()

    assert first.text == "function,class"
    assert second.text == "function,class"


class InitMiddleware:
    def __init__(self, log: RequestLog, counter: Counter) -> None:
        self._log = log
        self._counter = counter

    async def __call__(
        self, call_next: CallNext, context: RequestContext
    ) -> Response[Any]:
        self._log.entries.append(f"init:{self._counter.calls}")
        return await call_next(context)


@pytest.mark.asyncio
async def test_middleware_class_gets_dependencies_in_init() -> None:
    container = make_async_container(AppProvider())
    app = HeavySwag(
        _router(),
        middlewares=[InitMiddleware, function_middleware],
        di_resolver=DishkaResolver(container),
    )

    async with run_test(app) as client:
        first = await client.get("/log")
        second = await client.get("/log")

    await container.close()

    assert first.text == "init:0,function"
    assert second.text == "init:0,function"


@pytest.mark.asyncio
async def test_middleware_classes_share_scope_with_injected_calls() -> None:
    class NoInit:
        @inject
        async def __call__(
            self,
            call_next: CallNext,
            context: RequestContext,
            log: FromDishka[RequestLog],
        ) -> Response[Any]:
            log.entries.append("no-init")
            return await call_next(context)

    class WithDefaults:
        def __init__(self, *, log: RequestLog, label: str = "default") -> None:
            self.log = log
            self.log.entries.append(label)

        @inject
        async def __call__(
            self,
            call_next: CallNext,
            context: RequestContext,
            log: FromDishka[RequestLog],
        ) -> Response[Any]:
            assert log is self.log
            log.entries.append("call")
            return await call_next(context)

    container = make_async_container(AppProvider())
    app = HeavySwag(
        _router(),
        middlewares=[NoInit, WithDefaults, function_middleware],
        di_resolver=DishkaResolver(container),
    )
    try:
        async with run_test(app) as client:
            response = await client.get("/log")
            assert response.text == "no-init,default,call,function"
    finally:
        await container.close()


def test_middleware_class_without_annotation_fails_at_startup() -> None:
    class Untyped:
        def __init__(self, log) -> None:  # type: ignore[no-untyped-def]  # noqa: ANN001
            self._log = log

        async def __call__(
            self, call_next: CallNext, context: RequestContext
        ) -> Response[Any]:
            return await call_next(context)

    container = make_async_container(AppProvider())
    app = HeavySwag(
        _router(),
        middlewares=[Untyped],
        di_resolver=DishkaResolver(container),
    )

    with pytest.raises(TypeError, match="'log' has no annotation"):
        run_app(app)
