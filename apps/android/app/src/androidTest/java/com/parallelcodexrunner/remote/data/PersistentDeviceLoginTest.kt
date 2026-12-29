package com.parallelcodexrunner.remote.data

import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import androidx.test.platform.app.InstrumentationRegistry
import org.bouncycastle.math.ec.rfc7748.X25519
import java.io.IOException
import java.util.Base64
import java.util.UUID
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class PersistentDeviceLoginTest {
    private lateinit var context: Context
    private lateinit var prefix: String
    private lateinit var store: SecureStore
    private val json = Json { ignoreUnknownKeys = true }
    private val relayUrl = "https://persistent-login.example.test"
    private val offlineRelayUrl = "https://offline-persistent-login.example.test"
    private val trustedPrivateKey = Base64.getDecoder().decode("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")
    private val trustedPublicKey = x25519PublicKey(trustedPrivateKey)
    private val serverPrivateKey = ByteArray(32) { (it + 33).toByte() }
    private val serverPublicKey = x25519PublicKey(serverPrivateKey)

    private fun x25519PublicKey(privateKey: ByteArray): String {
        val publicKey = ByteArray(X25519.POINT_SIZE)
        X25519.generatePublicKey(privateKey, 0, publicKey, 0)
        return Base64.getEncoder().encodeToString(publicKey)
    }
    private val nonce = Base64.getEncoder().encodeToString(ByteArray(32) { (it + 7).toByte() })
    private val tokenCounter = AtomicInteger(0)
    private val original = TokenBundle("expired-access", "expired-refresh-test-credential-0123456789", 900,
                                       "persistent-login-qa-user", "persistent-login-qa-android", 1L)

    @Before
    fun prepareIsolatedKeystoreBackedState() {
        prefix = "persistent_login_qa_${UUID.randomUUID()}_"
        context = object : ContextWrapper(InstrumentationRegistry.getInstrumentation().targetContext) {
            override fun getSharedPreferences(name: String, mode: Int): SharedPreferences =
                baseContext.getSharedPreferences(prefix + name, mode)
        }
        store = SecureStore(context)
        store.put("x25519_private_v1", trustedPrivateKey)
        store.putString("relay_url", relayUrl)
        store.putString("relay_tokens", json.encodeToString(original))
    }

    @After
    fun removeOnlyTestPreferences() {
        for (name in listOf("pcr_remote_secure", "pcr_remote_secure_recovery")) {
            context.deleteSharedPreferences(prefix + name)
        }
    }

    private fun jsonResponse(request: Request, body: String, code: Int = 200): Response =
        Response.Builder()
            .request(request)
            .protocol(Protocol.HTTP_1_1)
            .code(code)
            .message("Test Relay")
            .body(body.toResponseBody("application/json".toMediaType()))
            .build()

    private fun handleRequest(request: Request): Response {
        val origin = "${request.url.scheme}://${request.url.host}"
        if (origin == offlineRelayUrl) {
            throw IOException("Simulated relay network outage")
        }
        val challenge = DeviceLoginChallenge(
            version = 1,
            purpose = "session-bootstrap",
            challengeId = "challenge-qa-1",
            deviceId = original.deviceId,
            userId = original.userId,
            publicKey = trustedPublicKey,
            authorizationGeneration = 1,
            relayUrl = relayUrl,
            serverPublicKey = serverPublicKey,
            nonce = nonce,
            expiresAt = "2099-01-01T00:00:00Z",
        )
        return when (request.url.encodedPath) {
            "/v1/auth/refresh" -> jsonResponse(
                request,
                """{"code":"refresh_expired","detail":"Refresh token expired"}""",
                code = 401,
            )
            "/v1/auth/device/challenge" -> jsonResponse(
                request,
                json.encodeToString(DeviceLoginChallenge.serializer(), challenge),
            )
            "/v1/auth/device" -> {
                val buffer = Buffer()
                request.body!!.writeTo(buffer)
                val body = json.parseToJsonElement(buffer.readUtf8()).jsonObject
                val expectedProof = createDeviceLoginProof(
                    trustedPrivateKey,
                    trustedPublicKey,
                    challenge,
                    original.deviceId,
                    original.userId,
                    relayUrl,
                )
                if (body["proof"]?.jsonPrimitive?.content != expectedProof) {
                    jsonResponse(request, """{"code":"invalid_proof","detail":"Invalid proof"}""", code = 401)
                } else {
                    val seq = tokenCounter.incrementAndGet()
                    val issued = original.copy(
                        accessToken = "fresh-access-$seq",
                        refreshToken = "fresh-refresh-$seq",
                        expiresIn = 3600,
                        issuedAtMillis = 0,
                    )
                    jsonResponse(request, json.encodeToString(TokenBundle.serializer(), issued))
                }
            }
            else -> jsonResponse(request, """{"detail":"Unexpected path ${request.url.encodedPath}"}""", code = 404)
        }
    }

    private fun api(secure: SecureStore = store) = RelayApi(
        secure,
        EnvelopeCrypto(secure),
        OkHttpClient.Builder().addInterceptor { handleRequest(it.request()) }.build(),
    )

    @Test
    fun expiredSessionRecoversAndSurvivesClientRecreationWithoutPairing() = runBlocking {
        val restored = api().ensureTokens()
        assertEquals(original.deviceId, restored.deviceId)
        assertEquals(original.userId, restored.userId)
        assertNotEquals(original.refreshToken, restored.refreshToken)
        assertTrue(restored.accessExpiresAtMillis > System.currentTimeMillis())
        assertEquals(restored, api(SecureStore(context)).ensureTokens())
    }

    @Test
    fun noSessionTokensStillRetainsTrustedIdentity() = runBlocking {
        store.putString("relay_tokens", json.encodeToString(original.copy(accessToken = "", refreshToken = "")))
        val restored = api().ensureTokens()
        assertEquals(original.deviceId, restored.deviceId)
        assertTrue(restored.accessToken.isNotBlank())
    }

    @Test
    fun networkLossDoesNotRemovePairingAndReconnectRecovers() {
        store.putString("relay_url", offlineRelayUrl)
        assertThrows(IOException::class.java) { runBlocking { api().ensureTokens() } }
        assertEquals(original, json.decodeFromString<TokenBundle>(store.getString("relay_tokens")!!))
        assertTrue(api().authenticated)
        store.putString("relay_url", relayUrl)
        assertEquals(original.deviceId, runBlocking { api().ensureTokens() }.deviceId)
    }

    @Test
    fun wrongKeyNeverSignsInOrDeletesStoredIdentity() {
        store.put("x25519_private_v1", ByteArray(32) { 19 })
        assertThrows(IllegalArgumentException::class.java) { runBlocking { api().ensureTokens() } }
        assertEquals(original, json.decodeFromString<TokenBundle>(store.getString("relay_tokens")!!))
        assertTrue(api().authenticated)
    }
}
