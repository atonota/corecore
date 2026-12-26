package au.com.ais.keycloak.webhook;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.keycloak.Config;
import org.keycloak.models.RealmModel;

class AuditRealmSettingsTest {

    @Test
    void mandatoryAuditReceiverRefusesMissingUrlOrKey() {
        for (Map<String, String> values : List.of(
                Map.of("audit-secret", "s".repeat(32)),
                Map.of("audit-url", "https://audit.example.test/events"))) {
            Config.Scope config = (Config.Scope) Proxy.newProxyInstance(
                    Config.Scope.class.getClassLoader(), new Class<?>[]{Config.Scope.class},
                    (proxy, method, args) -> switch (method.getName()) {
                        case "getBoolean" -> true;
                        case "get" -> values.get(args[0]);
                        default -> throw new AssertionError(method.getName());
                    });
            assertThrows(IllegalArgumentException.class,
                    () -> new WebhookEventListenerProviderFactory().init(config));
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void updatesOnlyEventSettingsAndSkipsRepeatedWrites() throws IOException {
        String packagedRealm = """
                {"realm":"platform","registrationAllowed":"${ATONOTA_REGISTRATION_ALLOWED:true}",
                 "enabledEventTypes":["LOGIN","LOGOUT","LOGIN_ERROR","UPDATE_EMAIL"],
                 "eventsEnabled":true,"eventsExpiration":65836800,"adminEventsEnabled":true,
                 "adminEventsDetailsEnabled":false,"attributes":{"adminEventsExpiration":"2592000"}}
                """;
        var desired = AuditRealmSettings.read(
                new ByteArrayInputStream(packagedRealm.getBytes(StandardCharsets.UTF_8)));
        assertEquals("platform", desired.realm());
        var values = new HashMap<String, Object>(Map.of(
                "EventsEnabled", false, "EnabledEventTypes", Set.of("REGISTER"),
                "EventsExpiration", 0L, "AdminEventsEnabled", false,
                "AdminEventsDetailsEnabled", true, "EventsListeners", Set.of("jboss-logging", "custom"),
                "adminEventsExpiration", "0"));
        var writes = new AtomicInteger();
        RealmModel realm = (RealmModel) Proxy.newProxyInstance(
                RealmModel.class.getClassLoader(), new Class<?>[]{RealmModel.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "getEnabledEventTypesStream" -> ((Set<String>) values.get("EnabledEventTypes")).stream();
                    case "getEventsListenersStream" -> ((Set<String>) values.get("EventsListeners")).stream();
                    case "getEventsExpiration" -> values.get("EventsExpiration");
                    case "isEventsEnabled", "isAdminEventsEnabled", "isAdminEventsDetailsEnabled" ->
                            values.get(method.getName().substring(2));
                    case "getAttribute" -> values.get(args[0]);
                    case "setAttribute" -> {
                        writes.incrementAndGet();
                        yield values.put((String) args[0], args[1]);
                    }
                    default -> {
                        if (!method.getName().startsWith("set")
                                || !values.containsKey(method.getName().substring(3))) {
                            throw new AssertionError(method.getName());
                        }
                        writes.incrementAndGet();
                        yield values.put(method.getName().substring(3), args[0]);
                    }
                });

        AuditRealmSettings.apply(realm, desired);

        assertEquals(desired.enabledEventTypes(), values.get("EnabledEventTypes"));
        assertEquals(Set.of("webhook", "custom"), values.get("EventsListeners"));
        assertEquals(65836800L, values.get("EventsExpiration"));
        assertEquals("2592000", values.get("adminEventsExpiration"));
        assertEquals(true, values.get("EventsEnabled"));
        assertEquals(true, values.get("AdminEventsEnabled"));
        assertEquals(false, values.get("AdminEventsDetailsEnabled"));
        assertEquals(7, writes.get());

        AuditRealmSettings.apply(realm, desired);

        assertEquals(7, writes.get());
    }
}
