"""Set-up and options pages."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from aiohttp import ClientError
import voluptuous as vol

from homeassistant.components.ai_task import AITaskEntityFeature
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .api import RevealApi, RevealAuthenticationError, RevealError, RevealLockedError
from .const import (
    CLASSIFIER_BUILT_IN,
    CLASSIFIER_NONE,
    CLASSIFIER_SERVER,
    CLASSIFIERS,
    CONF_ADMIN1_REGION,
    CONF_AI_COST_PER_CALL,
    CONF_AI_INSTRUCTIONS,
    CONF_AI_TASK_ENTITY,
    CONF_AI_TASK_ENTITY_STRONG,
    CONF_AUTO_CLASSIFY,
    CONF_AUTO_REQUEST_VIDEOS,
    CONF_CAMERA_CLASSIFY,
    CONF_CAMERA_NOTIFY,
    CONF_CAMERAS,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_TOKEN,
    CONF_CLASSIFIER_URL,
    CONF_COUNTRY,
    CONF_DOWNLOAD_PHOTOS,
    CONF_DOWNLOAD_VIDEOS,
    CONF_FALSE_POSITIVE_RETENTION_DAYS,
    CONF_LABEL_ALIASES,
    CONF_MIN_SCORE,
    CONF_NOTIFY_COOLDOWN,
    CONF_NOTIFY_DEVICES,
    CONF_ONLY_NOTIFY_LABELS,
    CONF_PERSISTENT_NOTIFICATIONS,
    CONF_QUIET_LABELS,
    CONF_SCAN_INTERVAL,
    CONF_SCENE_NOTES,
    CONF_VIDEO_REQUEST_LABELS,
    DEFAULT_AI_COST_PER_CALL,
    DEFAULT_LABEL_ALIASES,
    DEFAULT_MIN_SCORE,
    DEFAULT_NOTIFY_COOLDOWN,
    DEFAULT_QUIET_LABELS,
    DOMAIN,
    UPDATE_INTERVAL_MINUTES,
    classifier_mode,
)
from .health import async_ask_server, async_token_accepted
from .speciesnet.places import country_code, region_code, short_country_code

_LOGGER = logging.getLogger(__name__)

TEXT = selector.TextSelector()
MULTILINE = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))
SECRET = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
EMAIL = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL, autocomplete="username")
)
AI_TASK = selector.EntitySelector(selector.EntitySelectorConfig(domain="ai_task"))
CLASSIFIER = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=list(CLASSIFIERS),
        translation_key=CONF_CLASSIFIER,
        mode=selector.SelectSelectorMode.LIST,
    )
)


def _number(
    minimum: float,
    maximum: float,
    step: float = 1,
    unit: str | None = None,
    mode: selector.NumberSelectorMode = selector.NumberSelectorMode.BOX,
) -> selector.NumberSelector:
    config = selector.NumberSelectorConfig(min=minimum, max=maximum, step=step, mode=mode)
    if unit:  # unit_of_measurement must be a string when present
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _optional(key: str, current: Mapping[str, Any], default: Any = None) -> vol.Optional:
    """An optional field that shows the current value but can be cleared."""
    return vol.Optional(key, description={"suggested_value": current.get(key, default)})


def _check_places(user_input: dict[str, Any], hass: HomeAssistant) -> dict[str, str]:
    """Bring country and region into the form the models know, or complain."""
    errors = {}
    country = country_code(user_input.get(CONF_COUNTRY) or hass.config.country)
    if user_input.get(CONF_COUNTRY) and not country:
        errors[CONF_COUNTRY] = "unknown_country"
    region = user_input.get(CONF_ADMIN1_REGION)
    if region and country in ("USA", None):  # Only there do the models know states.
        if code := region_code(region):
            user_input[CONF_ADMIN1_REGION] = code
        else:
            errors[CONF_ADMIN1_REGION] = "unknown_region"
    return errors


def _check_ai(user_input: dict[str, Any], hass: HomeAssistant) -> dict[str, str]:
    """AI Task entities must be able to look at photos."""
    needed = AITaskEntityFeature.GENERATE_DATA | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    errors = {}
    for key in (CONF_AI_TASK_ENTITY, CONF_AI_TASK_ENTITY_STRONG):
        if entity_id := user_input.get(key):
            state = hass.states.get(entity_id)
            features = state.attributes.get("supported_features", 0) if state else 0
            if features & needed != needed:
                errors[key] = "ai_no_attachments"
    return errors


async def _async_check_server(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, str]:
    """The classifier server must answer."""
    user_input[CONF_CLASSIFIER_URL] = user_input[CONF_CLASSIFIER_URL].strip().rstrip("/")
    server = user_input[CONF_CLASSIFIER_URL], user_input.get(CONF_CLASSIFIER_TOKEN) or ""
    try:
        await async_ask_server(hass, *server)
        accepted = await async_token_accepted(hass, *server)
    except (ClientError, TimeoutError, OSError, ValueError):
        return {CONF_CLASSIFIER_URL: "cannot_reach_classifier"}
    return {} if accepted else {CONF_CLASSIFIER_TOKEN: "invalid_token"}


def _server_schema(current: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_CLASSIFIER_URL,
                description={"suggested_value": current.get(CONF_CLASSIFIER_URL)},
            ): URL,
            _optional(CONF_CLASSIFIER_TOKEN, current): SECRET,
        }
    )


class TactacamRevealConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in, then choose who sorts the photos."""

    VERSION = 1

    def __init__(self) -> None:
        self._account: dict[str, Any] = {}
        self._options: dict[str, Any] = {}

    async def _async_check_account(self, account: Mapping[str, Any]) -> dict[str, str]:
        api = RevealApi(self.hass, account[CONF_USERNAME], account[CONF_PASSWORD])
        try:
            await api.async_authenticate()
            await api.async_cameras()
        except RevealAuthenticationError:
            return {"base": "invalid_auth"}
        except RevealLockedError:
            return {"base": "too_many_attempts"}
        except RevealError as err:
            _LOGGER.warning("Unable to connect to Reveal: %s", err)
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Sign in to Reveal."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_USERNAME] = user_input[CONF_USERNAME].strip()
            # An attempt that was left halfway must not block this one.
            await self.async_set_unique_id(
                user_input[CONF_USERNAME].lower(), raise_on_progress=False
            )
            self._abort_if_unique_id_configured()
            errors = await self._async_check_account(user_input)
            if not errors:
                self._account = user_input
                return await self.async_step_classifier()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME,
                        description={"suggested_value": (user_input or {}).get(CONF_USERNAME)},
                    ): EMAIL,
                    vol.Required(CONF_PASSWORD): SECRET,
                }
            ),
            errors=errors,
        )

    async def async_step_classifier(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose who looks at the photos."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_places(user_input, self.hass) | _check_ai(user_input, self.hass)
            if not errors:
                self._options = user_input
                if user_input[CONF_CLASSIFIER] == CLASSIFIER_SERVER:
                    return await self.async_step_server()
                return self._create()
        current = user_input or {}
        return self.async_show_form(
            step_id="classifier",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CLASSIFIER, default=current.get(CONF_CLASSIFIER, CLASSIFIER_BUILT_IN)
                    ): CLASSIFIER,
                    _optional(
                        CONF_COUNTRY, current, None if user_input else self.hass.config.country
                    ): selector.CountrySelector(),
                    _optional(CONF_ADMIN1_REGION, current): TEXT,
                    _optional(CONF_AI_TASK_ENTITY, current): AI_TASK,
                }
            ),
            errors=errors,
        )

    async def async_step_server(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Where the classifier server is."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _async_check_server(self.hass, user_input)
            if not errors:
                self._options |= user_input
                return self._create()
        return self.async_show_form(
            step_id="server", data_schema=_server_schema(user_input or {}), errors=errors
        )

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title="Tactacam Reveal", data=self._account, options=self._options
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Reveal no longer accepts the saved password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        return await self._async_new_password(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the password at any time."""
        return await self._async_new_password(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _async_new_password(
        self, step_id: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_check_account({**entry.data, **user_input})
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): SECRET}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TactacamRevealOptionsFlow:
        """The options pages."""
        return TactacamRevealOptionsFlow()


class TactacamRevealOptionsFlow(OptionsFlowWithReload):
    """Options split into a short menu instead of one long form."""

    def __init__(self) -> None:
        self._page: dict[str, Any] = {}
        self._cameras: list[str] = []

    @property
    def _current(self) -> dict[str, Any]:
        """The options in use, with what earlier pages of this flow changed."""
        entry = self.config_entry
        options = {**entry.data, **entry.options, **self._page}
        options.pop(CONF_USERNAME, None)
        options.pop(CONF_PASSWORD, None)
        return options

    def _save(self, user_input: dict[str, Any], optional: tuple[str, ...] = ()) -> ConfigFlowResult:
        options = self._current
        for key in optional:  # Fields left empty are missing from user_input.
            options.pop(key, None)
        return self.async_create_entry(data=options | user_input)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a page."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["downloads", "classification", "notifications", "cameras"],
        )

    # -------------------------------------------------------------- downloads

    async def async_step_downloads(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """What is fetched and how long it is kept."""
        if user_input is not None:
            if user_input[CONF_AUTO_REQUEST_VIDEOS]:
                # Ask which animals trigger a request on a second page.
                self._page = user_input
                return await self.async_step_video_requests()
            return self._save(user_input)
        current = self._current
        return self.async_show_form(
            step_id="downloads",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=current.get(CONF_SCAN_INTERVAL, UPDATE_INTERVAL_MINUTES),
                    ): _number(1, 60, unit="min"),
                    vol.Required(
                        CONF_DOWNLOAD_PHOTOS, default=current.get(CONF_DOWNLOAD_PHOTOS, True)
                    ): bool,
                    vol.Required(
                        CONF_DOWNLOAD_VIDEOS, default=current.get(CONF_DOWNLOAD_VIDEOS, True)
                    ): bool,
                    vol.Required(
                        CONF_AUTO_REQUEST_VIDEOS,
                        default=current.get(CONF_AUTO_REQUEST_VIDEOS, False),
                    ): bool,
                    vol.Required(
                        CONF_PERSISTENT_NOTIFICATIONS,
                        default=current.get(CONF_PERSISTENT_NOTIFICATIONS, False),
                    ): bool,
                    vol.Required(
                        CONF_FALSE_POSITIVE_RETENTION_DAYS,
                        default=current.get(CONF_FALSE_POSITIVE_RETENTION_DAYS, 0),
                    ): _number(0, 3650, unit="days"),
                }
            ),
        )

    async def async_step_video_requests(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Shown after Downloads & storage when automatic requests are on."""
        if user_input is not None:
            # A blank field is left out of user_input, which clears the old
            # list and means "request every video".
            return self._save(user_input, (CONF_VIDEO_REQUEST_LABELS,))
        return self.async_show_form(
            step_id="video_requests",
            data_schema=vol.Schema({_optional(CONF_VIDEO_REQUEST_LABELS, self._current): TEXT}),
        )

    # --------------------------------------------------------- classification

    async def async_step_classification(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Who looks at the photos, and how strictly."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_places(user_input, self.hass) | _check_ai(user_input, self.hass)
            if not errors:
                # An emptied field must not bring back its old or default value.
                self._page = {
                    CONF_COUNTRY: None,
                    CONF_ADMIN1_REGION: None,
                    CONF_AI_TASK_ENTITY: None,
                    CONF_AI_TASK_ENTITY_STRONG: None,
                    CONF_AI_INSTRUCTIONS: None,
                    CONF_LABEL_ALIASES: "",
                    **user_input,
                }
                if user_input[CONF_CLASSIFIER] == CLASSIFIER_SERVER:
                    return await self.async_step_server()
                return self._save({})
        # After an error, show what was entered and nothing that was cleared.
        current = user_input if user_input is not None else self._current
        aliases = None if user_input is not None else DEFAULT_LABEL_ALIASES
        return self.async_show_form(
            step_id="classification",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CLASSIFIER, default=classifier_mode(current)): CLASSIFIER,
                    vol.Required(
                        CONF_AUTO_CLASSIFY, default=current.get(CONF_AUTO_CLASSIFY, True)
                    ): bool,
                    _optional(CONF_COUNTRY, _known_country(current)): selector.CountrySelector(),
                    _optional(CONF_ADMIN1_REGION, current): TEXT,
                    vol.Required(
                        CONF_MIN_SCORE, default=current.get(CONF_MIN_SCORE, DEFAULT_MIN_SCORE)
                    ): _number(0.5, 0.99, 0.01, mode=selector.NumberSelectorMode.SLIDER),
                    _optional(CONF_AI_TASK_ENTITY, current): AI_TASK,
                    _optional(CONF_AI_TASK_ENTITY_STRONG, current): AI_TASK,
                    _optional(CONF_AI_INSTRUCTIONS, current): MULTILINE,
                    _optional(CONF_LABEL_ALIASES, current, aliases): TEXT,
                    vol.Required(
                        CONF_AI_COST_PER_CALL,
                        default=current.get(CONF_AI_COST_PER_CALL, DEFAULT_AI_COST_PER_CALL),
                    ): _number(0, 1, 0.001, unit="USD"),
                }
            ),
        )

    async def async_step_server(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Where the classifier server is."""
        errors: dict[str, str] = {}
        current = self._current
        if user_input is not None:
            known = (current.get(CONF_CLASSIFIER_URL), current.get(CONF_CLASSIFIER_TOKEN))
            entered = (user_input[CONF_CLASSIFIER_URL], user_input.get(CONF_CLASSIFIER_TOKEN))
            # The rest of the page can be saved while a known server is off.
            if entered != known:
                errors = await _async_check_server(self.hass, user_input)
            if not errors:
                return self._save(user_input, (CONF_CLASSIFIER_TOKEN,))
            current = user_input
        return self.async_show_form(
            step_id="server", data_schema=_server_schema(current), errors=errors
        )

    # ---------------------------------------------------------- notifications

    async def async_step_notifications(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Who is told about what."""
        if user_input is not None:
            # An emptied list must not bring back the default one.
            return self._save(
                {CONF_QUIET_LABELS: "", **user_input},
                (CONF_NOTIFY_DEVICES, CONF_ONLY_NOTIFY_LABELS),
            )
        current = self._current
        classified = classifier_mode(current) != CLASSIFIER_NONE or any(
            current.get(key) for key in (CONF_AI_TASK_ENTITY, CONF_AI_TASK_ENTITY_STRONG)
        )
        return self.async_show_form(
            step_id="notifications" if classified else "notifications_off",
            data_schema=vol.Schema(
                {
                    _optional(CONF_NOTIFY_DEVICES, current): selector.DeviceSelector(
                        selector.DeviceSelectorConfig(integration="mobile_app", multiple=True)
                    ),
                    vol.Required(
                        CONF_NOTIFY_COOLDOWN,
                        default=current.get(CONF_NOTIFY_COOLDOWN, DEFAULT_NOTIFY_COOLDOWN),
                    ): _number(0, 240, unit="min"),
                    _optional(CONF_QUIET_LABELS, current, DEFAULT_QUIET_LABELS): TEXT,
                    _optional(CONF_ONLY_NOTIFY_LABELS, current): TEXT,
                }
            ),
        )

    async def async_step_notifications_off(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The same page with a hint: nothing is set up that sorts photos."""
        return await self.async_step_notifications(user_input)

    # ---------------------------------------------------------------- cameras

    async def async_step_cameras(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the cameras to customize."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._cameras = list(user_input.get("cameras") or [])
            if self._cameras:
                return await self.async_step_camera_settings()
            errors["base"] = "no_camera_selected"
        customized = self._current.get(CONF_CAMERAS) or {}
        titles = self._camera_titles()
        return self.async_show_form(
            step_id="cameras",
            errors=errors,
            description_placeholders={
                "customized": ", ".join(sorted(titles[folder] for folder in customized)) or "none"
            },
            data_schema=vol.Schema(
                {
                    vol.Required("cameras", default=[]): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=folder, label=title)
                                for folder, title in sorted(titles.items())
                            ],
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    def _camera_titles(self) -> dict[str, str]:
        """The current names of the cameras by archive folder."""
        customized = self._current.get(CONF_CAMERAS) or {}
        titles = {folder: folder.replace("_", " ") for folder in customized}
        # While Reveal cannot be reached there is only what was customized.
        if coordinator := getattr(self.config_entry, "runtime_data", None):
            titles |= {f: coordinator.camera_title(f) for f in coordinator.folders.values()}
        return titles

    async def async_step_camera_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Settings for the chosen cameras."""
        cameras = dict(self._current.get(CONF_CAMERAS) or {})
        if user_input is not None:
            settings = {k: v for k, v in user_input.items() if v not in (None, "")}
            reset = settings.pop("use_global", False)
            for camera in self._cameras:
                if reset:
                    cameras.pop(camera, None)
                else:
                    cameras[camera] = dict(settings)
            return self._save({CONF_CAMERAS: cameras})
        # Pre-fill from the first selected camera.
        current = cameras.get(self._cameras[0]) or {}
        return self.async_show_form(
            step_id="camera_settings",
            description_placeholders={
                "camera": ", ".join(self._camera_titles()[folder] for folder in self._cameras)
            },
            data_schema=vol.Schema(
                {
                    vol.Required("use_global", default=False): bool,
                    vol.Required(
                        CONF_CAMERA_CLASSIFY, default=current.get(CONF_CAMERA_CLASSIFY, True)
                    ): bool,
                    vol.Required(
                        CONF_CAMERA_NOTIFY, default=current.get(CONF_CAMERA_NOTIFY, True)
                    ): bool,
                    _optional(CONF_ONLY_NOTIFY_LABELS, current): TEXT,
                    _optional(CONF_QUIET_LABELS, current): TEXT,
                    _optional(CONF_SCENE_NOTES, current): MULTILINE,
                }
            ),
        )


def _known_country(current: Mapping[str, Any]) -> dict[str, Any]:
    """The country for its selector, which only takes two-letter codes."""
    return {CONF_COUNTRY: short_country_code(current.get(CONF_COUNTRY))}
