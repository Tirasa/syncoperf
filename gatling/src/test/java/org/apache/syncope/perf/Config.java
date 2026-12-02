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

import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Workload configuration, supplied by the Python orchestrator through environment variables.
 *
 * <p>The Gatling Maven plugin may fork a JVM, so environment variables are more reliable than
 * Maven system properties. Every value has a safe default so the simulation can also be run by
 * hand.
 */
final class Config {

    private static final List<String> SCENARIO_ORDER = List.of("read", "search", "crud", "login");

    final String baseUrl;
    final String adminUser;
    final String adminPassword;
    final String usernamePrefix;
    final String userPassword;
    final String emailDomain;
    final int seedUsers;
    final int virtualUsers;
    final int durationSeconds;
    final int thinkTimeMs;
    final int loginThinkTimeMs;
    final int searchPageSize;
    final List<String> attrs;
    final Map<String, Integer> virtualUsersByScenario;

    private Config() {
        baseUrl = trimTrailingSlash(env("SYNCOPERF_BASE_URL", "http://127.0.0.1:18080/syncope/rest"));
        adminUser = env("SYNCOPERF_ADMIN_USER", "admin");
        adminPassword = env("SYNCOPERF_ADMIN_PASSWORD", "password");
        usernamePrefix = env("SYNCOPERF_USERNAME_PREFIX", "perf");
        userPassword = env("SYNCOPERF_USER_PASSWORD", "password123");
        emailDomain = env("SYNCOPERF_EMAIL_DOMAIN", "example.com");
        seedUsers = positiveInt("SYNCOPERF_SEED_USERS", 100_000);
        virtualUsers = positiveInt("SYNCOPERF_VUS", 50);
        durationSeconds = positiveInt("SYNCOPERF_DURATION_SECONDS", 900);
        thinkTimeMs = positiveInt("SYNCOPERF_THINK_TIME_MS", 100);
        loginThinkTimeMs = positiveInt("SYNCOPERF_LOGIN_THINK_TIME_MS", 2_000);
        searchPageSize = positiveInt("SYNCOPERF_SEARCH_PAGE_SIZE", 10);
        attrs = csv(env("SYNCOPERF_ATTRS", "email"));
        virtualUsersByScenario = allocate(virtualUsers, weights(env("SYNCOPERF_WEIGHTS", "read=35,search=25,crud=30,login=10")));

        if (baseUrl.isEmpty()) {
            throw new IllegalStateException("SYNCOPERF_BASE_URL must not be empty");
        }
        if (attrs.isEmpty()) {
            throw new IllegalStateException("SYNCOPERF_ATTRS must contain at least one schema");
        }
    }

    static Config fromEnvironment() {
        return new Config();
    }

    Duration duration() {
        return Duration.ofSeconds(durationSeconds);
    }

    int vus(final String scenario) {
        return virtualUsersByScenario.getOrDefault(scenario, 0);
    }

    private static String env(final String name, final String defaultValue) {
        String value = System.getenv(name);
        return value == null || value.isBlank() ? defaultValue : value.trim();
    }

    private static int positiveInt(final String name, final int defaultValue) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            return defaultValue;
        }
        try {
            int parsed = Integer.parseInt(value.trim());
            return parsed > 0 ? parsed : defaultValue;
        } catch (NumberFormatException e) {
            return defaultValue;
        }
    }

    private static List<String> csv(final String value) {
        List<String> result = new ArrayList<>();
        for (String part : value.split(",")) {
            String trimmed = part.trim();
            if (!trimmed.isEmpty()) {
                result.add(trimmed);
            }
        }
        return result;
    }

    private static Map<String, Double> weights(final String value) {
        Map<String, Double> result = new LinkedHashMap<>();
        for (String part : value.split(",")) {
            String[] pair = part.split("=", 2);
            if (pair.length == 2) {
                try {
                    result.put(pair[0].trim(), Double.parseDouble(pair[1].trim()));
                } catch (NumberFormatException e) {
                    // ignore malformed entry; defaults below cover the known scenarios
                }
            }
        }
        if (result.isEmpty()) {
            result.put("read", 35.0);
            result.put("search", 25.0);
            result.put("crud", 30.0);
            result.put("login", 10.0);
        }
        return result;
    }

    /**
     * Largest-remainder allocation of the total virtual users to the scenarios.
     */
    private static Map<String, Integer> allocate(final int total, final Map<String, Double> weights) {
        Map<String, Integer> result = new LinkedHashMap<>();
        double sum = SCENARIO_ORDER.stream().mapToDouble(s -> Math.max(0.0, weights.getOrDefault(s, 0.0))).sum();
        if (sum <= 0.0) {
            sum = SCENARIO_ORDER.size();
            SCENARIO_ORDER.forEach(s -> weights.put(s, 1.0));
        }

        List<Map.Entry<String, Double>> fractions = new ArrayList<>();
        int allocated = 0;
        for (String scenario : SCENARIO_ORDER) {
            double exact = Math.max(0.0, weights.getOrDefault(scenario, 0.0)) / sum * total;
            int floor = (int) Math.floor(exact);
            result.put(scenario, floor);
            allocated += floor;
            fractions.add(Map.entry(scenario, exact - floor));
        }

        fractions.sort(Comparator.<Map.Entry<String, Double>>comparingDouble(Map.Entry::getValue).reversed());
        int remaining = total - allocated;
        for (int i = 0; i < remaining; i++) {
            String scenario = fractions.get(i % fractions.size()).getKey();
            result.merge(scenario, 1, Integer::sum);
        }

        return result;
    }

    private static String trimTrailingSlash(final String value) {
        String result = value;
        while (result.endsWith("/")) {
            result = result.substring(0, result.length() - 1);
        }
        return result;
    }

    @Override
    public String toString() {
        return String.format(Locale.ROOT,
                "Config{baseUrl=%s, seedUsers=%d, vus=%d (%s), duration=%ds, attrs=%s}",
                baseUrl, seedUsers, virtualUsers, virtualUsersByScenario, durationSeconds, attrs);
    }
}
