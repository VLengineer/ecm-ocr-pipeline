"""Генератор бессрочных JWT-токенов (HS256) для RAG-индексатора.

Это единственный способ получить токен: админ-ключей и X-API-Key в сервисе
больше нет. По умолчанию токен бессрочный: claim ``exp`` не добавляется
(сервер его не требует). Если нужен срочный токен, задай ``--ttl`` в
секундах. Один и тот же токен подходит для Swagger (кнопка Authorize),
n8n и любых скриптов.

Использование (секрет = JWT_SECRET из окружения/``services/.env``):
    python get_token.py --secret "<JWT_SECRET>"
    python get_token.py --secret "<JWT_SECRET>" --sub n8n
    python get_token.py --secret "<JWT_SECRET>" --ttl 7200   # срочный, TTL в секундах

``--ttl 0`` — бессрочный токен (по умолчанию); отрицательный TTL отклоняется.
Секрет можно сгенерировать: python secret.py
"""

import argparse
import json
import time

import jwt

#: TTL токена по умолчанию — 0, то есть бессрочный (claim ``exp`` не добавляется).
DEFAULT_TTL_SECONDS = 0


def build_token(
    secret: str,
    subject: str,
    scopes: list[str],
    iss: str | None,
    aud: str | None,
    ttl: int | None = DEFAULT_TTL_SECONDS,
) -> str:
    """Собирает и подписывает JWT (HS256).

    Args:
        secret: Секрет подписи.
        subject: claim ``sub``.
        scopes: права через пробел в claim ``scope`` (пусто — все права).
        iss: необязательный claim ``iss``.
        aud: необязательный claim ``aud``.
        ttl: время жизни в секундах; ``None``/``0`` — бессрочный токен
            (``exp`` не добавляется).

    Raises:
        ValueError: если TTL отрицательный.
    """
    effective_ttl = DEFAULT_TTL_SECONDS if ttl is None else ttl
    if effective_ttl < 0:
        raise ValueError("TTL не может быть отрицательным")

    now = int(time.time())
    payload = {
        "sub": subject,
        "iat": now,  # обязателен: сервер проверяет require=["iat", "sub"]
    }
    if effective_ttl > 0:
        payload["exp"] = now + effective_ttl  # срочный токен
    # effective_ttl == 0 -> claim exp не добавляется, токен бессрочный.
    if iss:
        payload["iss"] = iss
    if aud:
        payload["aud"] = aud
    if scopes:
        payload["scope"] = " ".join(scopes)
    # Без scope токен универсальный (все права) — по умолчанию scope не добавляются.
    return jwt.encode(payload, secret, algorithm="HS256")


def main() -> None:
    parser = argparse.ArgumentParser(description="Выпустить бессрочный JWT (HS256)")
    parser.add_argument("--secret", help="JWT_SECRET (если не задан — запросится интерактивно)")
    parser.add_argument("--sub", default="external-service", help="claim sub (имя пользователя/сервиса)")
    parser.add_argument(
        "--scope",
        action="append",
        dest="scopes",
        metavar="SCOPE",
        help="не обязательно; rag:read / rag:index / rag:admin. Без scope — все права",
    )
    # По умолчанию iss/aud НЕ добавляются: сервер проверяет их только если заданы
    # JWT_ISSUER / JWT_AUDIENCE (по умолчанию они пустые — проверять нечего).
    parser.add_argument("--iss", default=None, help="claim iss (только если у сервера задан JWT_ISSUER)")
    parser.add_argument("--aud", default=None, help="claim aud (только если у сервера задан JWT_AUDIENCE)")
    parser.add_argument(
        "--ttl",
        type=int,
        default=DEFAULT_TTL_SECONDS,
        help=(
            "секунды до истечения; 0 — бессрочный токен "
            f"(по умолчанию {DEFAULT_TTL_SECONDS})"
        ),
    )
    args = parser.parse_args()

    if args.ttl < 0:
        parser.error("--ttl не может быть отрицательным")

    secret = args.secret or input("Вставьте секрет (JWT_SECRET): ").strip()
    if not secret:
        parser.error("секрет не может быть пустым")

    token = build_token(
        secret=secret,
        subject=args.sub,
        scopes=args.scopes or [],
        iss=args.iss,
        aud=args.aud or None,
        ttl=args.ttl,
    )

    print(token)
    claims = jwt.decode(token, options={"verify_signature": False})
    print(json.dumps(claims, ensure_ascii=False, indent=2), flush=True)
    if "exp" in claims:
        print(f"истекает: {claims['exp']} (TTL {args.ttl} с)")
    else:
        print("exp отсутствует -> токен бессрочный")


if __name__ == "__main__":
    main()
