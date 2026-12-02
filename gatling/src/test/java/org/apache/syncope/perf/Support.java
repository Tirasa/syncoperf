/*
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
package org.apache.syncope.perf;

import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;

/**
 * Payload and username helpers. The schema set is discovered by the Python orchestrator and
 * passed through {@code SYNCOPERF_ATTRS}; the default production content only has {@code email},
 * while the FIT content also requires {@code fullname}, {@code surname} and {@code userId}.
 */
final class Support {

    static final String USER_CR_CLASS = "org.apache.syncope.common.lib.request.UserCR";
    static final String USER_UR_CLASS = "org.apache.syncope.common.lib.request.UserUR";

    private Support() {
    }

    static String randomUsername(final Config config) {
        int index = ThreadLocalRandom.current().nextInt(config.seedUsers);
        return String.format(Locale.ROOT, "%s%06d", config.usernamePrefix, index);
    }

    static String uniqueUsername() {
        return "tmp" + UUID.randomUUID().toString().replace("-", "");
    }

    static String createBody(final String username, final Config config) {
        StringBuilder body = new StringBuilder(256);
        body.append("{\"_class\":\"").append(USER_CR_CLASS).append("\"")
                .append(",\"realm\":\"/\"")
                .append(",\"username\":\"").append(json(username)).append("\"")
                .append(",\"password\":\"").append(json(config.userPassword)).append("\"")
                .append(",\"plainAttrs\":[");

        for (int i = 0; i < config.attrs.size(); i++) {
            String schema = config.attrs.get(i);
            if (i > 0) {
                body.append(',');
            }
            body.append("{\"schema\":\"").append(json(schema)).append("\"")
                    .append(",\"values\":[\"").append(json(attrValue(schema, username, config))).append("\"]}");
        }

        return body.append("]}").toString();
    }

    static String updateBody(final String key, final String username, final Config config) {
        String schema = config.attrs.get(0);
        String value = updatedAttrValue(schema, username, config);

        return "{\"_class\":\"" + USER_UR_CLASS + "\""
                + ",\"key\":\"" + json(key) + "\""
                + ",\"plainAttrs\":[{\"operation\":\"ADD_REPLACE\""
                + ",\"attr\":{\"schema\":\"" + json(schema) + "\""
                + ",\"values\":[\"" + json(value) + "\"]}}]}";
    }

    private static String attrValue(final String schema, final String username, final Config config) {
        return switch (schema) {
            case "email", "userId" -> username + "@" + config.emailDomain;
            case "fullname" -> "Perf " + username;
            case "firstname" -> "Perf";
            case "surname" -> "User";
            default -> username;
        };
    }

    private static String updatedAttrValue(final String schema, final String username, final Config config) {
        return switch (schema) {
            case "email", "userId" -> username + "-u@" + config.emailDomain;
            case "fullname" -> "Perf " + username + "-u";
            case "firstname", "surname" -> "Updated";
            default -> username + "-u";
        };
    }

    static String json(final String value) {
        StringBuilder result = new StringBuilder(value.length() + 8);
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"' -> result.append("\\\"");
                case '\\' -> result.append("\\\\");
                case '\b' -> result.append("\\b");
                case '\f' -> result.append("\\f");
                case '\n' -> result.append("\\n");
                case '\r' -> result.append("\\r");
                case '\t' -> result.append("\\t");
                default -> {
                    if (c < 0x20) {
                        result.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    } else {
                        result.append(c);
                    }
                }
            }
        }
        return result.toString();
    }
}
