package net.atonota.keycloak.events;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import jakarta.persistence.EntityManager;
import java.lang.reflect.Proxy;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.ServiceLoader;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.keycloak.events.Event;
import org.keycloak.events.EventStoreProviderFactory;
import org.keycloak.events.EventType;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.admin.AuthDetails;
import org.keycloak.events.admin.OperationType;
import org.keycloak.events.jpa.AdminEventEntity;
import org.keycloak.events.jpa.EventEntity;
import org.keycloak.events.jpa.JpaEventStoreProviderFactory;

class PrivateEventStoreTest {

    private static final String IP = "203.0.113.7";
    private static final long EVENT_TIME = 1798300000123L;
    private final AtomicReference<Object> row = new AtomicReference<>();
    private final EntityManager manager = (EntityManager) Proxy.newProxyInstance(
            EntityManager.class.getClassLoader(), new Class<?>[]{EntityManager.class},
            (proxy, method, args) -> {
                if (!method.getName().equals("persist")) {
                    throw new AssertionError(method.getName());
                }
                row.set(args[0]);
                return null;
            });

    @Test
    void registersAnOverrideOfTheBuiltInJpaStore() {
        var builtIn = new JpaEventStoreProviderFactory();
        var provider = ServiceLoader.load(EventStoreProviderFactory.class).stream()
                .filter(candidate -> candidate.type() == PrivateEventStoreFactory.class)
                .findFirst().orElseThrow().get();

        assertEquals(builtIn.getId(), provider.getId());
        assertTrue(provider.order() > builtIn.order());
    }

    @Test
    void preservesAddressAndTimeOnSignInEventsWithoutSecretsCodesOrSessions() {
        var store = new PrivateEventStoreFactory.PrivateEventStore(null, manager);
        for (EventType eventType : new EventType[]{EventType.LOGIN, EventType.LOGOUT, EventType.LOGIN_ERROR}) {
            Event event = new Event();
            event.setType(eventType);
            event.setTime(EVENT_TIME);
            event.setUserId("user");
            event.setSessionId("session-secret-1");
            event.setIpAddress(IP);
            Map<String, String> details = new LinkedHashMap<>();
            details.put("auth_method", "openid-connect");
            details.put("code_id", "code-secret-1");
            details.put("password", "pass-secret-1");
            details.put("totp", "654321");
            details.put("refresh_token_id", "refresh-secret-1");
            details.put("session_state", "session-secret-1");
            event.setDetails(details);

            store.onEvent(event);

            EventEntity stored = (EventEntity) row.get();
            assertEquals("user", stored.getUserId());
            assertEquals(EVENT_TIME, stored.getTime());
            assertEquals(IP, stored.getIpAddress());
            assertNull(stored.getSessionId());
            String detailsJson = stored.getDetailsJson();
            assertTrue(detailsJson.contains("openid-connect"));
            assertFalse(detailsJson.contains("code-secret-1"));
            assertFalse(detailsJson.contains("pass-secret-1"));
            assertFalse(detailsJson.contains("654321"));
            assertFalse(detailsJson.contains("refresh-secret-1"));
            assertFalse(detailsJson.contains("session-secret-1"));
            assertEquals("session-secret-1", event.getSessionId());
            assertEquals("code-secret-1", event.getDetails().get("code_id"));
        }
    }

    @Test
    void omitsAddressOnNonSignInUserEvent() {
        var store = new PrivateEventStoreFactory.PrivateEventStore(null, manager);
        Event event = new Event();
        event.setType(EventType.UPDATE_EMAIL);
        event.setUserId("user");
        event.setSessionId("session-secret-2");
        event.setIpAddress(IP);

        store.onEvent(event);

        EventEntity stored = (EventEntity) row.get();
        assertEquals("user", stored.getUserId());
        assertNull(stored.getIpAddress());
        assertNull(stored.getSessionId());
        assertEquals(IP, event.getIpAddress());
    }

    @Test
    void persistsAdminEventWithoutAddressOrRepresentation() {
        var store = new PrivateEventStoreFactory.PrivateEventStore(null, manager);
        AdminEvent event = new AdminEvent();
        event.setOperationType(OperationType.UPDATE);
        event.setRepresentation("{\"credential\":\"hidden\"}");
        AuthDetails auth = new AuthDetails();
        auth.setUserId("admin");
        auth.setIpAddress(IP);
        event.setAuthDetails(auth);

        store.onEvent(event, true);

        AdminEventEntity stored = (AdminEventEntity) row.get();
        assertEquals("admin", stored.getAuthUserId());
        assertNull(stored.getAuthIpAddress());
        assertNull(stored.getRepresentation());
        assertEquals(IP, event.getAuthDetails().getIpAddress());
    }
}
