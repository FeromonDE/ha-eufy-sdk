"""Regression tests for bitfield switch reads and safe writes."""

# ruff: noqa: INP001, S101, SLF001

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.eufy_sdk.switch import EufyBitmaskSwitch

VENDOR_AI_MASK = 0x8007
DECODED_AI_MASK = 0x30003


class TestEufyBitmaskSwitch(IsolatedAsyncioTestCase):
    """Preserve all known detection bits; never guess a missing mask."""

    def _entity(
        self,
        value: float | str | dict[str, object] | None,
        *,
        decoded: float | str | dict[str, object] | None = None,
        bit: int = 0x4,
    ) -> EufyBitmaskSwitch:
        entity = EufyBitmaskSwitch.__new__(EufyBitmaskSwitch)
        entity._sn = "camera"
        entity._prop = "aiDetectType"
        entity._bit = bit
        entity._spec = {"name": "aiDetectType", "writable": True, "reported": True}
        entity._assumed_value = None
        entity.coordinator = Mock(
            data={
                "camera": {
                    "state": {"aiDetectType": value},
                    "decodedState": {"motion": {"aiDetectType": decoded}},
                }
            }
        )
        entity.write = AsyncMock()
        return entity

    def test_mask_uses_reported_numeric_state(self) -> None:
        """Keep zero, product-specific high bits and integral numeric values."""
        for reported, expected in (
            (0, 0),
            (0x8007, 0x8007),
            (float(0x8007), 0x8007),
        ):
            with self.subTest(reported=reported):
                assert self._entity(reported)._mask() == expected

    def test_raw_state_takes_precedence_over_decoded_state(self) -> None:
        """A usable direct value is not overwritten by an older decoded value."""
        actual = self._entity(VENDOR_AI_MASK, decoded=DECODED_AI_MASK)._mask()
        assert actual == VENDOR_AI_MASK

    async def test_decoded_ai_mask_recovers_unknown_switches(self) -> None:
        """Bridge diagnostics carry a null raw mask and usable SDK motion mask."""
        entity = self._entity(None, decoded=0x30003)
        assert entity._mask() == DECODED_AI_MASK
        assert entity.is_on is False

        await entity.async_turn_on()
        entity.write.assert_awaited_once_with(0x30007)

    def test_each_detect_bit_reads_from_decoded_mask(self) -> None:
        """People, faces, pets and vehicles are read independently."""
        for bit, expected in ((0x1, True), (0x2, True), (0x4, False), (0x8, False)):
            with self.subTest(bit=bit):
                assert self._entity(None, decoded=0x30003, bit=bit).is_on is expected

    def test_optimistic_value_is_released_to_decoded_value(self) -> None:
        """A delayed refresh returns to real decoded state, not unknown."""
        entity = self._entity(None, decoded=0x30003, bit=0x4)
        entity._assumed_value = 0x30007
        assert entity.is_on is True

        entity._assumed_value = None
        assert entity.is_on is False

        motion = entity.coordinator.data["camera"]["decodedState"]["motion"]
        motion["aiDetectType"] = 0x30007
        assert entity.is_on is True

    async def test_missing_mask_refuses_writes(self) -> None:
        """Do not synthesize 0x30000: doing so clears people's existing settings."""
        entity = self._entity(None)
        assert entity.is_on is None
        with pytest.raises(HomeAssistantError, match="no valid current bitmask"):
            await entity.async_turn_on()
        with pytest.raises(HomeAssistantError, match="no valid current bitmask"):
            await entity.async_turn_off()
        entity.write.assert_not_awaited()

    async def test_a_json_value_reads_unknown_and_is_not_overwritten(self) -> None:
        """A non-scalar raw value is not replaced by a guessed number."""
        entity = self._entity(
            '{"ai_detect_type":196623,"ai_switch":1,"ai_use_global":1,'
            '"ai_notification":2147483648,"channel":0}',
            decoded=0x30003,
        )
        assert entity.is_on is None
        with pytest.raises(HomeAssistantError):
            await entity.async_turn_on()
        entity.write.assert_not_awaited()

    async def test_invalid_decoded_values_refuse_writes(self) -> None:
        """Refuse booleans and non-integral decoded values, not just missing ones."""
        for decoded in (True, -1, 1.5, {"value": 0x30003}):
            with self.subTest(decoded=decoded):
                entity = self._entity(None, decoded=decoded)
                assert entity.is_on is None
                with pytest.raises(HomeAssistantError):
                    await entity.async_turn_on()
                entity.write.assert_not_awaited()

    async def test_a_numeric_string_is_the_mask_for_both_read_and_write(self) -> None:
        """Read and write agree on decimal masks returned as strings."""
        entity = self._entity("32775")
        assert entity._mask() == VENDOR_AI_MASK
        assert entity.is_on is True
        await entity.async_turn_off()
        entity.write.assert_awaited_once_with(0x8003)

    async def test_write_preserves_device_specific_bits(self) -> None:
        """Change only the requested bit using real coordinator state."""
        entity = self._entity(0x8007)

        await entity.async_turn_off()
        entity.write.assert_awaited_once_with(0x8003)

        entity.write.reset_mock()
        entity.coordinator.data["camera"]["state"]["aiDetectType"] = 0x8003

        await entity.async_turn_on()
        entity.write.assert_awaited_once_with(0x8007)

    async def test_decoded_mask_preserves_other_detection_bits(self) -> None:
        """Do not turn off human/face when changing pet detection."""
        entity = self._entity(None, decoded=0x30003, bit=0x8)
        await entity.async_turn_on()
        entity.write.assert_awaited_once_with(0x3000B)

    async def test_zero_mask_does_not_inject_enable_bits(self) -> None:
        """A reported zero is authoritative rather than a missing value."""
        entity = self._entity(0)
        await entity.async_turn_on()
        entity.write.assert_awaited_once_with(0x4)
