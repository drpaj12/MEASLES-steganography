#!/usr/bin/env python3
"""
Reed-Solomon error correction helpers for MEASLES steganography.

MESSAGE_SIZE   = 30 bytes  (fits a tinyURL)
RS_ERROR_BYTES =  8 bytes  -> encoded block = 38 bytes = 304 bits
"""

# Default message and error correction sizes (tunable as needed)
MESSAGE_SIZE   = 30
RS_ERROR_BYTES = 8

try:
    from reedsolo import RSCodec
    REED_SOLOMON_AVAILABLE = True
except ImportError:
    REED_SOLOMON_AVAILABLE = False
    print("Note: reedsolo not available, using fallback (no error correction)")


def rs_encode(data_bytes):
    """
    Pad / truncate data_bytes to MESSAGE_SIZE, then Reed-Solomon encode.
    Returns bytes of length MESSAGE_SIZE + RS_ERROR_BYTES (= 38 bytes).
    """
    if len(data_bytes) < MESSAGE_SIZE:
        data_bytes = data_bytes + bytes(MESSAGE_SIZE - len(data_bytes))
    else:
        data_bytes = data_bytes[:MESSAGE_SIZE]

    if not REED_SOLOMON_AVAILABLE:
        return data_bytes + bytes(RS_ERROR_BYTES)

    rs = RSCodec(RS_ERROR_BYTES)
    encoded = rs.encode(data_bytes)
    return bytes(encoded)


def rs_decode(encoded_bytes):
    """
    Reed-Solomon decode.  Returns bytearray of length MESSAGE_SIZE.
    Raises ReedSolomonError if the block is uncorrectable.
    """
    expected_len = MESSAGE_SIZE + RS_ERROR_BYTES

    if len(encoded_bytes) < expected_len:
        encoded_bytes = encoded_bytes + bytes(expected_len - len(encoded_bytes))

    if not REED_SOLOMON_AVAILABLE:
        return bytearray(encoded_bytes[:MESSAGE_SIZE])

    rs = RSCodec(RS_ERROR_BYTES)
    decoded = rs.decode(encoded_bytes)
    # reedsolo rs.decode() returns a namedtuple (message, msgecc, errata_pos)
    # index [0] to get the message bytes.
    msg = decoded[0] if isinstance(decoded, tuple) else decoded
    return bytearray(msg[:MESSAGE_SIZE])


def bytes_to_bits(data_bytes):
    """Convert bytes to a list of bits (MSB first)."""
    bits = []
    for byte in data_bytes:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    return bits


def bits_to_bytes(bits):
    """Convert a list of bits (MSB first) back to bytearray."""
    result = bytearray()
    for i in range(0, len(bits) - 7, 8):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i + j]
        result.append(byte)
    return result


def get_message_bits():
    """Total bits per encoded message = (MESSAGE_SIZE + RS_ERROR_BYTES) * 8."""
    return (MESSAGE_SIZE + RS_ERROR_BYTES) * 8
