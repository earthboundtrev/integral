package com.earthboundtrev.integral.spike.sync

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.util.Base64

class PairingInviteTest {
    @Test
    fun decode_validInvite() {
        val inner = JSONObject()
            .put("v", 1)
            .put("h", "192.168.1.10")
            .put("p", 54321)
            .put("f", "a".repeat(64))
            .put("t", "token")
            .put("e", 1_900_000_000L)
        val b64 = Base64.getUrlEncoder().withoutPadding().encodeToString(inner.toString().toByteArray())
        val invite = PairingInvite.decode("integral-pair-v1.$b64")
        assertEquals("192.168.1.10", invite.host)
        assertEquals(54321, invite.port)
        assertEquals("token", invite.token)
        assertEquals(1_900_000_000L, invite.expiresAtUnix)
    }

    @Test
    fun decode_rejectsGarbage() {
        assertThrows(PairingInvite.InvalidInviteException::class.java) {
            PairingInvite.decode("not-a-code")
        }
    }

    @Test
    fun decode_rejectsWrongVersion() {
        val inner = JSONObject()
            .put("v", 2)
            .put("h", "10.0.0.1")
            .put("p", 1)
            .put("f", "a".repeat(64))
            .put("t", "t")
            .put("e", 9_999_999_999L)
        val b64 = Base64.getUrlEncoder().withoutPadding().encodeToString(inner.toString().toByteArray())
        assertThrows(PairingInvite.InvalidInviteException::class.java) {
            PairingInvite.decode("integral-pair-v1.$b64")
        }
    }

    @Test
    fun decode_acceptsExpiredForCallerToCheck() {
        val inner = JSONObject()
            .put("v", 1)
            .put("h", "10.0.0.1")
            .put("p", 44321)
            .put("f", "a".repeat(64))
            .put("t", "tok")
            .put("e", 1L)
        val b64 = Base64.getUrlEncoder().withoutPadding().encodeToString(inner.toString().toByteArray())
        val invite = PairingInvite.decode("integral-pair-v1.$b64")
        assert(invite.expiresAtUnix < System.currentTimeMillis() / 1000)
    }

    @Test
    fun matchCode_format() {
        val code = SyncNetCopy.pairingMatchCode(
            desktopFp = "a".repeat(64),
            peerFp = "b".repeat(64),
            token = "secret-token",
        )
        assertEquals(9, code.length)
        assert(code.contains("-"))
    }
}