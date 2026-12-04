package net.atonota.keycloak.events;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import jakarta.persistence.EntityManager;
import java.lang.reflect.Proxy;
import java.util.ServiceLoader;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.keycloak.events.Event;
import org.keycloak.events.EventType;
import org.keycloak.events.EventStoreProviderFactory;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.admin.AuthDetails;
import org.keycloak.events.admin.OperationType;
import org.keycloak.events.jpa.AdminEventEntity;
import org.keycloak.events.jpa.EventEntity;
import org.keycloak.events.jpa.JpaEventStoreProviderFactory;

class PrivateEventStoreTest {

    private static final String IP = "203.0.113.7";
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
    void persistsUserEventWithoutAddress() {
        var store = new PrivateEventStoreFactory.PrivateEventStore(null, manager);
        Event event = new Event();
        event.setType(EventType.LOGIN);
        event.setUserId("user");
        event.setIpAddress(IP);

        store.onEvent(event);

        EventEntity stored = (EventEntity) row.get();
        assertEquals("user", stored.getUserId());
        assertNull(stored.getIpAddress());
        assertEquals(IP, event.getIpAddress());
    }

    @Test
    void persistsAdminEventWithoutAddress() {
        var store = new PrivateEventStoreFactory.PrivateEventStore(null, manager);
        AdminEvent event = new AdminEvent();
        event.setOperationType(OperationType.UPDATE);
        AuthDetails auth = new AuthDetails();
        auth.setUserId("admin");
        auth.setIpAddress(IP);
        event.setAuthDetails(auth);

        store.onEvent(event, false);

        AdminEventEntity stored = (AdminEventEntity) row.get();
        assertEquals("admin", stored.getAuthUserId());
        assertNull(stored.getAuthIpAddress());
        assertEquals(IP, event.getAuthDetails().getIpAddress());
    }
}
