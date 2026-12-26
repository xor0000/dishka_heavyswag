# dishka-heavyswag

[Dishka](https://github.com/reagento/dishka) integration for
[heavyswag](https://github.com/xor0000/heavyswag). [Pypi page](https://pypi.org/project/dishka-heavyswag/).


## Install 

```
uv add dishka_heavyswag
```

| Name             | What it is for                                                                         |
|------------------|----------------------------------------------------------------------------------------|
| `DishkaResolver` | `HeavySwag(..., di_resolver=DishkaResolver(container))` — connects a container to the app |
| `FromDishka`     | marks a parameter to be resolved from the container                                    |
| `inject`         | injection into a middleware (a function or a class)                                    |


## Example

```python
from typing import NamedTuple, Protocol, Any
from uuid import UUID, uuid4

from heavyswag import HeavyRouter, HeavySwag
from heavyswag.specify import Request, Response
from heavyswag.middlewares import CallNext, RequestContext
from dishka_heavyswag import FromDishka, inject



class Resourse(NamedTuple):
    id: UUID
    title: str


class ResourseIDGenerator(Protocol):
    def __call__(self) -> UUID: ...

class ResourseUUID4GeneratorImpl:
    def __call__(self) -> UUID:
        return uuid4()


class Interactor:
    def __init__(self, repo: ResourseIDGenerator) -> None:
        self._repo = repo

    async def __call__(self, name: str) -> Resourse:
        return Resourse(self._repo(), name)



class PrintRandomIDMiddleware:
    def __init__(self, repo: ResourseIDGenerator) -> None:
        self.repo = repo

    async def __call__(
        self,
        call_next: CallNext,
        context: RequestContext,
    ) -> Response[Any]:
        print(self.repo())
        return await call_next(context)

@inject
async def print_random_id(
    call_next: CallNext,
    context: RequestContext,
    generate_id: FromDishka[ResourseIDGenerator],
) -> Response[Any]:
    print(generate_id())
    return await call_next(context)


router = HeavyRouter("/")


class GetRandomResourse(NamedTuple):
    resourse_name: str


@router.get("/{resourse_name}")
async def controller(
    _: Request,
    dto: GetRandomResourse,
    get_resource: FromDishka[Interactor],
) -> Resourse:
    return await get_resource(dto.resourse_name)


if __name__ == "__main__":
    from dishka import Provider, Scope, make_async_container
    from dishka_heavyswag import DishkaResolver
    from heavyswag import HeavySwag, run_app
    import uvicorn



    provider = Provider(scope=Scope.REQUEST)
    provider.provide(ResourseUUID4GeneratorImpl, provides=ResourseIDGenerator)
    provider.provide(Interactor)

    container = make_async_container(provider)


    app = HeavySwag(
        router,
        di_resolver=DishkaResolver(container),
        middlewares=[PrintRandomIDMiddleware, print_random_id],
    )
    uvicorn.run(run_app(app))
```
