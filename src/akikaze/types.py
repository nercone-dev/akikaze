import contextlib

import soyokaze
from soyokaze import Response, WebSocketConnection
from soyokaze.forwarded import ForwardedClient, TrustedProxies
from typing import Any, Awaitable, Callable, ClassVar, Dict, Iterable, Iterator, Mapping, MutableMapping, Optional, Tuple, Union

from .exceptions import RequestBodyError

Scope = MutableMapping[str, Any]

class RequestBody(soyokaze.NativeBody):
    """A body still arriving from a client, whose failures to arrive are
    raised as :class:`RequestBodyError`, so they are answered as the client's.

    Only reading it raises that: the same :class:`soyokaze.Error` from
    anything else, such as a request the application sends, is left as it is.
    A body that failed once fails the same way when read again.
    """

    def __init__(self, holder: soyokaze.Message) -> None:
        super().__init__(holder)
        self.failure: Optional[Tuple[int, soyokaze.Error]] = None

    @contextlib.contextmanager
    def reading(self) -> Iterator[None]:
        """Raises what fails inside as :class:`RequestBodyError`."""
        if self.failure is None:
            try:
                yield
                return
            except soyokaze.LimitError as error:
                self.failure = (413, error)
            except soyokaze.TimeoutError as error:
                self.failure = (408, error)
            except (soyokaze.ProtocolError, soyokaze.ClosedError, soyokaze.StreamError, soyokaze.IOError) as error:
                self.failure = (400, error)
        status, cause = self.failure
        raise RequestBodyError(status) from cause

    async def collect(self) -> bytes:
        with self.reading():
            return await super().collect()

    async def read(self) -> Optional[bytes]:
        with self.reading():
            return await super().read()

class Request(soyokaze.Request):
    """A :class:`soyokaze.Request` with what Akikaze adds for one request.

    ``scope`` is free for middleware and dependencies to keep values in for
    the length of the request. ``path_params`` holds the percent-decoded
    values of the path template's parameters once a route matched.
    ``trusted_proxies`` are the proxies whose forwarding fields
    :meth:`remote` believes; the application sets them from its own.
    """

    def __init__(self, method: Union[soyokaze.Method, str], target: str, *, headers: Optional[Union[soyokaze.Headers, Mapping[str, Union[str, bytes]], Iterable[Tuple[str, Union[str, bytes]]]]] = None, body: soyokaze.Body = None, version: Optional[soyokaze.Version] = None, trailers: Optional[soyokaze.Headers] = None, compression: Optional[soyokaze.Compression] = None, scope: Optional[Scope] = None, path_params: Optional[Dict[str, str]] = None, trusted_proxies: Optional[TrustedProxies] = None) -> None:
        super().__init__(method=method, target=target, headers=headers, body=body, version=version, trailers=trailers, compression=compression)
        self.scope: Scope = scope if scope is not None else {}
        self.path_params: Dict[str, str] = path_params if path_params is not None else {}
        self.trusted_proxies: Optional[TrustedProxies] = trusted_proxies
        self.resolved: Optional[ForwardedClient] = None

    NO_PROXIES: ClassVar[Optional[TrustedProxies]] = None
    """The :class:`soyokaze.TrustedProxies` that trust nobody, made once
    when first needed."""

    def remote(self) -> ForwardedClient:
        """Who sent this request: the client behind :attr:`trusted_proxies`,
        or the peer itself when none of them forwarded it.

        Forwarding fields (``X-Forwarded-For`` and the rest, or
        ``Forwarded``) count only from a trusted peer, as
        :meth:`soyokaze.TrustedProxies.resolve` reads them, so a client
        cannot claim another address by writing one. ``address`` and ``port``
        are ``None`` where they are not known, as for a peer on a Unix
        socket with no trusted proxy; ``proto`` and ``host`` are what the
        nearest trusted proxy reported. Worked out once, then kept.

        Raises :class:`soyokaze.InvalidError` for a request a server did not
        receive (one built in a test, say), which names no peer.
        """
        if self.resolved is None:
            proxies = self.trusted_proxies
            if proxies is None:
                if Request.NO_PROXIES is None:
                    Request.NO_PROXIES = TrustedProxies()
                proxies = Request.NO_PROXIES
            self.resolved = proxies.resolve(self)
        return self.resolved

    @classmethod
    def of(cls, request: soyokaze.Request) -> "Request":
        """``request`` as an Akikaze request, sharing its headers and body.

        A body still arriving becomes a :class:`RequestBody`, in both.

        A request that already is one is returned as it is. Nothing is
        copied, so reading the body of either reads the same body.
        """
        if isinstance(request, cls):
            return request
        body = request.body
        if isinstance(body, soyokaze.NativeBody) and not isinstance(body, RequestBody) and body.holder is not None:
            request.body = RequestBody(body.holder)
        made = cls(request.method, request.target, body=request.body, version=request.version, trailers=request.trailers, compression=request.compression)
        made.headers = request.headers
        made.connection_id = request.connection_id
        made.client = request.client
        made.message = request.message
        made.security = request.security
        return made

Handler = Callable[[Request], Awaitable[Response]]
WebSocketHandler = Callable[[WebSocketConnection, Request], Awaitable[None]]

Middleware = Callable[[Request, Handler], Awaitable[Response]]
