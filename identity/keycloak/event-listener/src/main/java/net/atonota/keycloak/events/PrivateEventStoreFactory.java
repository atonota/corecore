package net.atonota.keycloak.events;

import jakarta.persistence.EntityManager;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import org.keycloak.connections.jpa.JpaConnectionProvider;
import org.keycloak.events.Event;
import org.keycloak.events.EventStoreProvider;
import org.keycloak.events.EventType;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.jpa.JpaEventStoreProvider;
import org.keycloak.events.jpa.JpaEventStoreProviderFactory;
import org.keycloak.models.KeycloakSession;

/**
 * Keeps Keycloak's JPA queries and expiry jobs while preserving client IP addresses and timestamps
 * on sign-in events (Law No. 5651, G-117) and stripping passwords, codes, session identifiers and
 * non-sign-in IP addresses from stored rows.
 */
public final class PrivateEventStoreFactory extends JpaEventStoreProviderFactory {

    private static final Set<EventType> SIGN_IN_TYPES =
            Set.of(EventType.LOGIN, EventType.LOGOUT, EventType.LOGIN_ERROR);

    private static final Set<String> FORBIDDEN_DETAIL_PARTS = Set.of(
            "password", "passwd", "pwd", "secret", "token", "session", "code", "otp", "magickey", "cookie");

    @Override
    public int order() {
        return 1;
    }

    @Override
    public EventStoreProvider create(KeycloakSession session) {
        var connection = session.getProvider(JpaConnectionProvider.class);
        return new PrivateEventStore(session, connection.getEntityManager());
    }

    static boolean isForbiddenDetailKey(String detailKey) {
        if (detailKey == null) {
            return true;
        }
        String normalized = detailKey.toLowerCase(Locale.ROOT);
        for (String marker : FORBIDDEN_DETAIL_PARTS) {
            if (normalized.contains(marker)) {
                return true;
            }
        }
        return false;
    }

    static final class PrivateEventStore extends JpaEventStoreProvider {

        PrivateEventStore(KeycloakSession session, EntityManager entityManager) {
            super(session, entityManager);
        }

        @Override
        public void onEvent(Event event) {
            Event stored = event.clone();
            if (stored.getType() == null || !SIGN_IN_TYPES.contains(stored.getType())) {
                stored.setIpAddress(null);
            }
            stored.setSessionId(null);
            Map<String, String> details = stored.getDetails();
            if (details != null) {
                details.keySet().removeIf(PrivateEventStoreFactory::isForbiddenDetailKey);
            }
            super.onEvent(stored);
        }

        @Override
        public void onEvent(AdminEvent event, boolean includeRepresentation) {
            AdminEvent stored = new AdminEvent(event);
            if (stored.getAuthDetails() != null) {
                stored.getAuthDetails().setIpAddress(null);
            }
            super.onEvent(stored, false);
        }
    }
}
