"""HTTPS only, no redirects/proxies; errors contain no request body or tokens."""
import json
import ssl
import socket
import urllib.error
import urllib.parse
import urllib.request


def create_tls_context():
    """Prefer OS-native certificate validation; never retry without verification."""
    try:
        import truststore
    except ImportError:
        return ssl.create_default_context(), 'Python/OpenSSL'
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context, 'truststore (системное хранилище)'


class APIError(Exception):
    def __init__(self, service, code=0, retryable=False, reason=''):
        self.service = service
        self.code = code if type(code) is int else 0
        self.retryable = retryable
        self.reason = reason
        # Reasons are application constants only; never pass raw exception text here.
        super().__init__(f'{service}: ошибка API ({self.code})' + (f'; {reason}' if reason else ''))


def network_reason(exc):
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        code = getattr(cause, 'verify_code', None)
        details = {
            9: 'сертификат ещё не действует; проверьте дату компьютера',
            10: 'истёк срок действия сертификата',
            18: 'самоподписанный сертификат',
            19: 'в цепочке есть недоверенный самоподписанный сертификат',
            20: 'не найден доверенный издатель сертификата',
            21: 'не удалось построить цепочку доверия',
            23: 'сертификат отозван',
            62: 'имя сервера не совпадает с сертификатом',
        }
        detail = details.get(code, '')
        return 'TLS: не удалось проверить сертификат сервера' + (f' ({detail})' if detail else '')
    if isinstance(cause, ssl.SSLError):
        return 'TLS: ошибка защищённого соединения'
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return 'истекло время ожидания ответа сервера'
    if isinstance(cause, socket.gaierror):
        return 'DNS: не удалось определить адрес сервера'
    if isinstance(cause, ConnectionRefusedError):
        return 'сервер или сетевой фильтр отклонил соединение'
    if isinstance(cause, ConnectionResetError):
        return 'соединение сброшено сервером или сетевым фильтром'
    return 'сетевая ошибка соединения'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Transport:
    def __init__(self):
        self.tls_context, self.tls_backend = create_tls_context()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=self.tls_context))

    def request(self, url, *, service, body=None, headers=None, timeout=40):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise APIError(service, reason='недопустимый адрес HTTPS')
        req = urllib.request.Request(url, data=body, headers=headers or {},
                                     method='POST' if body is not None else 'GET')
        try:
            with self.opener.open(req, timeout=timeout) as res:
                payload = res.read(2_000_001)
                if len(payload) > 2_000_000:
                    raise APIError(service, reason='ответ сервера превышает допустимый размер')
                value = json.loads(payload)
                if not isinstance(value, dict):
                    raise APIError(service, reason='сервер вернул неожиданный формат JSON')
                return value
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise APIError(service, code, code == 429 or code >= 500) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise APIError(service, 0, True, network_reason(exc)) from None
        except (ValueError, UnicodeError):
            raise APIError(service, reason='сервер вернул ответ, который не удалось прочитать как JSON') from None
