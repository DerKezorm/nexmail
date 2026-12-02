"""The fixed error codes of the module immich. The page shows ``immich.errors.<code>`` (the module's words), the iPhone
apps their own words for the same code; ``ImmichError.message`` is English, for an answer or the log. Values that
belong to a refusal (the rights missing, a size and the limit) travel with it (``values``)."""

from __future__ import annotations

from typing import Any

#: code -> HTTP status.
CODES = {
    # The operator has not switched Immich on, or has switched it off.
    "immich_off": 403,
    # The operator has not given this account the right "Immich allowed" (module konten).
    "immich_not_allowed": 403,
    # The operator has not yet named the address of the Immich of this server.
    "immich_no_address": 409,
    # Only the operator changes the settings of the server.
    "immich_not_operator": 403,
    # The person has no connection (or one made for another address of the operator).
    "immich_not_connected": 409,
    # What the operator typed is not an address of an Immich (http or https, a host, a port, no path).
    "immich_address_invalid": 422,
    # An address that is never reached (link-local, a metadata service of a cloud machine).
    "immich_address_refused": 422,
    # The key typed is no key (empty, too long, characters a key never has).
    "immich_key_invalid": 422,
    # Immich refused the key (deleted, or never one of this Immich).
    "immich_key_refused": 422,
    # The key lacks rights the app needs; ``missing`` names them.
    "immich_rights_missing": 422,
    # The server cannot reach the Immich, it took too long, or its certificate is not trusted.
    "immich_unreachable": 502,
    "immich_timeout": 504,
    "immich_tls": 502,
    # Immich answers with a redirect (the address leads elsewhere).
    "immich_redirect": 502,
    # Immich answered with an error of its own, or something that is not what was asked for.
    "immich_failed": 502,
    "immich_unreadable": 502,
    # The answer of Immich was larger than any answer of its kind may be.
    "immich_too_large": 502,
    # The photo or video is not there (deleted, in the bin, or not the key's to read).
    "immich_not_found": 404,
    # This kind of thing the app does not take (a video where the app takes photos only).
    "immich_kind_refused": 422,
    # Larger than the app takes; ``size`` and ``limit`` in bytes.
    "immich_over_limit": 413,
    # A form of the photo the app does not offer ("mail" in an app without the choice).
    "immich_form_invalid": 422,
    # Many requests of the person at once: try again in a moment.
    "immich_busy": 503,
    # A search without a word, a day or a month that is none, a page that is none.
    "immich_search_empty": 422,
    "immich_until_invalid": 422,
    "immich_page_invalid": 422,
    # The app has no people (the tab "Personen"), or the key may not read people and faces.
    "immich_no_people": 409,
}


class ImmichError(Exception):
    """A refusal of the module: ``code`` one of ``CODES``, ``status`` its HTTP status, ``values`` what belongs to it
    (``missing``, ``size``, ``limit``)."""

    def __init__(self, code: str, message: str, **values: Any) -> None:
        if code not in CODES:
            raise ValueError(f"unknown immich error code {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = CODES[code]
        self.values = values


#: The English sentence of each code, for whoever uses the API directly; the page has its own words.
MESSAGES = {
    "immich_off": "Immich is switched off on this server.",
    "immich_not_allowed": "Your operator has not allowed Immich for your account.",
    "immich_no_address": "The operator has not named the address of Immich yet.",
    "immich_not_operator": "Only an operator changes this.",
    "immich_not_connected": "No Immich is connected.",
    "immich_address_invalid": "This is not an address of an Immich.",
    "immich_address_refused": "This address is never reached.",
    "immich_key_invalid": "This is not an API key of Immich.",
    "immich_key_refused": "Immich refused the API key.",
    "immich_rights_missing": "The API key lacks permissions.",
    "immich_unreachable": "The server cannot reach Immich.",
    "immich_timeout": "Immich took too long.",
    "immich_tls": "The certificate of Immich is not trusted.",
    "immich_redirect": "Immich answers with a redirect.",
    "immich_failed": "Immich answered with an error.",
    "immich_unreadable": "The answer of Immich could not be read.",
    "immich_too_large": "The answer of Immich is too large.",
    "immich_not_found": "This photo is not there.",
    "immich_kind_refused": "This app does not take this kind of file.",
    "immich_over_limit": "The file is larger than this app takes.",
    "immich_form_invalid": "This form is not offered here.",
    "immich_busy": "Many photos are on their way right now. Try again in a moment.",
    "immich_search_empty": "There is nothing to look for.",
    "immich_until_invalid": "This is not a day or a month.",
    "immich_page_invalid": "This is not a page.",
    "immich_no_people": "People are not offered here.",
}


def fail(code: str, **values: Any) -> ImmichError:
    return ImmichError(code, MESSAGES.get(code, "Immich did not work."), **values)
