# Copyright 2026 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Snap app/service operations, implemented as calls to the snapd REST API's /v2/apps endpoint."""

from __future__ import annotations

import typing
from typing import Any

from . import _client, _errors, _utils

if typing.TYPE_CHECKING:
    from collections.abc import Iterable

    from typing_extensions import Self

# /v2/apps


# Not a dataclass so we can cleanly provide a smaller API surface (e.g. no astuple).
class ServiceInfo:
    """The status of a single snap service."""

    def __init__(self, snap: str, name: str, active: bool, enabled: bool):
        self._snap = snap
        self._name = name
        self._active = active
        self._enabled = enabled

    @classmethod
    def _from_dict(cls, info_dict: dict[str, Any]) -> Self:
        # NOTE: snapd omits 'active' and 'enabled' when they are false (they're omitempty in its
        # client.AppInfo), so absence means false, not unknown. 'snap' and 'name' are always
        # present, so their absence means a response we don't understand.
        active = info_dict.get('active', False)
        enabled = info_dict.get('enabled', False)
        if not isinstance(active, bool) or not isinstance(enabled, bool):
            raise TypeError(f'expected booleans, got active={active!r}, enabled={enabled!r}')
        snap = info_dict['snap']
        name = info_dict['name']
        if not isinstance(snap, str) or not isinstance(name, str):
            raise TypeError(f'expected strings, got snap={snap!r}, name={name!r}')
        return cls(snap=snap, name=name, active=active, enabled=enabled)

    @property
    def snap(self) -> str:
        """The name of the snap the service belongs to."""
        return self._snap

    @property
    def name(self) -> str:
        """The service's name within the snap, for example ``daemon`` for ``lxd.daemon``.

        This is the name to pass to :func:`start`, :func:`stop`, and :func:`restart`.
        """
        return self._name

    @property
    def active(self) -> bool:
        """Whether the service is currently running, as shown by ``snap services``.

        A socket- or timer-activated service that hasn't been triggered yet is not active, even
        though it is ready to start on demand. A ``oneshot`` service is not active once it has
        finished running.
        """
        return self._active

    @property
    def enabled(self) -> bool:
        """Whether the service is enabled to start automatically, as shown by ``snap services``."""
        return self._enabled

    def __repr__(self) -> str:
        return (
            f'{type(self).__name__}('
            f'snap={self.snap!r}'
            f', name={self.name!r}'
            f', active={self.active!r}'
            f', enabled={self.enabled!r}'
            ')'
        )


def list_services(snap: str) -> list[ServiceInfo]:
    """Get the services of an installed snap, and whether each is running and enabled.

    This function implements the semantics of the ``snap services`` command, restricted to a
    single snap. Every service the snap declares is included, whether or not it is running.

    Args:
        snap: The name of the snap whose services to list.

    Returns:
        A list of :class:`ServiceInfo` objects, one per service, sorted by service name. A stopped
        service is included, with :attr:`ServiceInfo.active` false. An installed snap with no
        services gives an empty list.

    Raises:
        ValueError: if the snap name is empty, blank, has leading or trailing whitespace, contains
            a comma or a dot, or is not a single path segment.
        NotInstalledError: if the snap is not installed.
        BadResponseError: if snapd's description of the services isn't one we can read.
        Error: (or a subtype) if the services could not be listed for another reason. A failed
            query is always an error: it never gives an empty list or a service reported as
            stopped.

    ::

        for service in list_services('lxd'):
            if service.enabled and not service.active:
                start('lxd', service.name)
    """
    # NOTE: The name is sent as a query parameter rather than in the path, but it's validated as
    # a path segment all the same -- a name that isn't one can't be a snap, and the probe below
    # builds a path from it, where an unusable name would raise ValueError from inside an
    # exception handler and mask the error being classified. snapd reads the 'names' parameter
    # as a comma-separated list of 'snap' or 'snap.app' names, so a comma or a dot would ask it
    # for something other than one snap's services.
    _utils.raise_if_not_path_segment(snap)
    _utils.raise_if_not_comma_list_safe(snap, label='snap name')
    if '.' in snap:
        raise ValueError(f'snap name must not contain a dot: {snap!r}')
    try:
        result = _client.get('/v2/apps', query={'select': 'service', 'names': snap})
    except _errors._NotFoundError as e:
        # NOTE: snapd sends snap-not-found when called with 'names': snap only if:
        # * The snap isn't installed -- we convert this to NotInstalledError here.
        # snap-not-found -> NotInstalledError: This endpoint operates on installed snaps.
        raise _errors.NotInstalledError._from(e) from None
    except _errors.AppNotFoundError:
        # NOTE: snapd sends app-not-found when called with 'names': snap and 'select': 'service'
        # if the snap is installed but has no services. The probe confirms that it's installed
        # rather than trusting that reading, so a snap that vanished between the two calls is
        # still reported as not installed rather than as having no services.
        if error := _utils.check_installed(snap):
            raise error from None
        return []
    if not isinstance(result, list):
        raise _errors.BadResponseError(
            message=f'Unexpected response type {type(result).__name__!r} for the services of snap {snap!r}, expected a "list"',  # noqa: E501
            response=result,
        )
    result = typing.cast('list[Any]', result)
    try:
        services = [ServiceInfo._from_dict(info) for info in result]
    except (KeyError, TypeError, AttributeError) as e:
        # A field we require is missing, or holds something we can't read. Reported rather than
        # skipped: leaving a service out would look like the snap not having it.
        raise _errors.BadResponseError(
            message=f"Could not read snapd's description of the services of snap {snap!r}: {e!r}",
            response=result,
        ) from None
    # NOTE: snapd only ever returns the services of the snap that was asked for, but a service of
    # some other snap here would be reported as belonging to this one, so it's checked.
    if any(service.snap != snap for service in services):
        raise _errors.BadResponseError(
            message=f'snapd returned services of another snap when asked for those of {snap!r}',
            response=result,
        )
    return sorted(services, key=lambda service: service.name)


def start(snap: str, services: str | Iterable[str] | None = None, *, enable: bool = False) -> None:
    """Start snap services.

    Args:
        snap: The name of the snap whose services to start.
        services: Names of services within the snap to start, as a single name or an iterable of
            names. If ``None`` (the default), all of the snap's services are started. If an empty
            iterable, no services are started and no request is made -- but the snap must still
            be installed.
        enable: If ``True``, also enable the services to start automatically at boot.

    Raises:
        ValueError: if the snap name is empty, blank, or is not a single path segment, or if a
            service name is empty or blank.
        NotInstalledError: if the snap is not installed.
        AppNotFoundError: if the snap is installed but has no service with a given name, or if
            all services were requested and the snap has no services at all.
        ChangeError: if the change fails (for example, the service fails to start).

    ::

        # Start every service the snap has.
        start('lxd')
        # Start one service.
        start('lxd', 'daemon')
        # Start several.
        start('lxd', ['daemon', 'user-daemon'])
        # Start none of them -- a no-op, but still an error if lxd isn't installed.
        start('lxd', [])
    """
    _post_action('start', snap, services, {'enable': True} if enable else None)


def stop(snap: str, services: str | Iterable[str] | None = None, *, disable: bool = False) -> None:
    """Stop snap services.

    Args:
        snap: The name of the snap whose services to stop.
        services: Names of services within the snap to stop, as a single name or an iterable of
            names. If ``None`` (the default), all of the snap's services are stopped. If an empty
            iterable, no services are stopped and no request is made -- but the snap must still
            be installed.
        disable: If ``True``, also disable the services from starting automatically at boot.

    Raises:
        ValueError: if the snap name is empty, blank, or is not a single path segment, or if a
            service name is empty or blank.
        NotInstalledError: if the snap is not installed.
        AppNotFoundError: if the snap is installed but has no service with a given name, or if
            all services were requested and the snap has no services at all.
        ChangeError: if the change fails (for example, the service fails to stop).
    """
    _post_action('stop', snap, services, {'disable': True} if disable else None)


def restart(snap: str, services: str | Iterable[str] | None = None) -> None:
    """Restart snap services.

    Args:
        snap: The name of the snap whose services to restart.
        services: Names of services within the snap to restart, as a single name or an iterable
            of names. If ``None`` (the default), all of the snap's services are restarted. If an
            empty iterable, no services are restarted and no request is made -- but the snap must
            still be installed.

    Raises:
        ValueError: if the snap name is empty, blank, or is not a single path segment, or if a
            service name is empty or blank.
        NotInstalledError: if the snap is not installed.
        AppNotFoundError: if the snap is installed but has no service with a given name, or if
            all services were requested and the snap has no services at all.
        ChangeError: if the change fails (for example, the service fails to restart).
    """
    _post_action('restart', snap, services)


def _post_action(
    action: str,
    snap: str,
    services: str | Iterable[str] | None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Validate the arguments and post an action for a snap's services to /v2/apps.

    Makes no request when no services were requested, beyond confirming the snap is installed.
    """
    # NOTE: The name is sent in the request body rather than the path, but it's validated as a
    # path segment all the same -- a name that isn't one can't be a snap, and the not-installed
    # probe below builds a path from it, where an unusable name would raise ValueError from
    # inside an exception handler and mask the error being classified.
    _utils.raise_if_not_path_segment(snap)
    services = None if services is None else _utils.as_list(services)
    if services is not None:
        _utils.raise_if_empty_or_blank(services, label='service name')
        if not services:
            # NOTE: No services were requested, so there is nothing to act on. The snap itself is
            # still named, so it's checked the way a request naming a service would have checked
            # it: asking a snap that isn't installed to do nothing is an error, not a no-op.
            # 'system'/'core' get no special treatment here -- /v2/apps has no system alias, and
            # core is an ordinary snap to it.
            if error := _utils.check_installed(snap):
                raise error
            return
    # NOTE: Naming the snap itself is how snapd is asked to act on all of its services.
    names = [f'{snap}.{service}' for service in services] if services else [snap]
    body: dict[str, Any] = {'action': action, 'names': names, **(extra or {})}
    try:
        _client.post('/v2/apps', body=body)
    except _errors._NotFoundError as e:
        # NOTE: snapd sends snap-not-found when called with 'names': [snap] only if:
        # * The snap isn't installed -- we convert this to NotInstalledError here.
        # snap-not-found -> NotInstalledError: This endpoint operates on installed snaps.
        raise _errors.NotInstalledError._from(e) from None
    except _errors.AppNotFoundError:
        # NOTE: snapd sends app-not-found when called with 'names': [snap] if:
        # * The snap is installed but has no services.
        # NOTE: snapd sends app-not-found when called with 'names': [snap.service, ...] if:
        # * The snap is installed but has no service by that name.
        # * The snap is not installed -- we convert this case to NotInstalledError here.
        if error := _utils.check_installed(snap):
            raise error from None
        raise
