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

import static io.gatling.javaapi.core.CoreDsl.constantConcurrentUsers;
import static io.gatling.javaapi.core.CoreDsl.exec;
import static io.gatling.javaapi.core.CoreDsl.exitHereIfFailed;
import static io.gatling.javaapi.core.CoreDsl.jsonPath;
import static io.gatling.javaapi.core.CoreDsl.scenario;
import static io.gatling.javaapi.core.CoreDsl.StringBody;
import static io.gatling.javaapi.http.HttpDsl.http;
import static io.gatling.javaapi.http.HttpDsl.status;

import io.gatling.javaapi.core.ChainBuilder;
import io.gatling.javaapi.core.PopulationBuilder;
import io.gatling.javaapi.core.Simulation;
import io.gatling.javaapi.http.HttpProtocolBuilder;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * Shared definition of the mixed REST workload.
 *
 * <p>The warm-up and measured simulations are identical; only the duration supplied by the
 * orchestrator differs. Warm-up results are discarded by the runner.
 */
public abstract class AbstractBenchmarkSimulation extends Simulation {

    protected final Config config = Config.fromEnvironment();

    protected final void configure() {
        HttpProtocolBuilder protocol = http
                .baseUrl(config.baseUrl)
                .acceptHeader("application/json")
                .contentTypeHeader("application/json")
                .userAgentHeader("syncope-perf/1.0")
                .basicAuth(config.adminUser, config.adminPassword)
                .disableCaching();

        ChainBuilder read = exec(session -> session.set("username", Support.randomUsername(config)))
                .exec(http("read.user")
                        .get("/users/#{username}?details=false")
                        .check(status().is(200)))
                .pause(Duration.ofMillis(config.thinkTimeMs));

        ChainBuilder search = exec(session -> session.set("username", Support.randomUsername(config)))
                .exec(http("search.user")
                        .get("/users?realm=/&fiql=username%3D%3D#{username}&details=false&page=0&size="
                                + config.searchPageSize)
                        .check(status().is(200)))
                .pause(Duration.ofMillis(config.thinkTimeMs));

        ChainBuilder crud = exec(session -> {
            String username = Support.uniqueUsername();
            return session
                    .set("username", username)
                    .set("createBody", Support.createBody(username, config));
        })
                .exec(http("crud.create")
                        .post("/users")
                        .header("Prefer", "return-no-content")
                        .body(StringBody("#{createBody}"))
                        .check(status().is(201)))
                .exec(exitHereIfFailed())
                .pause(Duration.ofMillis(config.thinkTimeMs))
                .exec(http("crud.read")
                        .get("/users/#{username}?details=false")
                        .check(status().is(200))
                        .check(jsonPath("$.key").saveAs("key")))
                .exec(exitHereIfFailed())
                .pause(Duration.ofMillis(config.thinkTimeMs))
                .exec(session -> session.set("updateBody",
                        Support.updateBody(session.getString("key"), session.getString("username"), config)))
                .exec(http("crud.update")
                        .patch("/users/#{key}")
                        .header("Prefer", "return-no-content")
                        .body(StringBody("#{updateBody}"))
                        .check(status().is(204)))
                .exec(exitHereIfFailed())
                .pause(Duration.ofMillis(config.thinkTimeMs))
                .exec(http("crud.delete")
                        .delete("/users/#{key}")
                        .header("Prefer", "return-no-content")
                        .check(status().is(204)))
                .exec(exitHereIfFailed())
                .pause(Duration.ofMillis(config.thinkTimeMs));

        ChainBuilder login = exec(http("auth.login")
                .post("/accessTokens/login")
                .check(status().is(204)))
                .pause(Duration.ofMillis(config.loginThinkTimeMs));

        List<PopulationBuilder> populations = new ArrayList<>();
        addIfActive(populations, "read", read);
        addIfActive(populations, "search", search);
        addIfActive(populations, "crud", crud);
        addIfActive(populations, "login", login);

        if (populations.isEmpty()) {
            throw new IllegalStateException("No scenario has at least one virtual user; check SYNCOPERF_VUS and "
                    + "SYNCOPERF_WEIGHTS");
        }

        setUp(populations.toArray(new PopulationBuilder[0])).protocols(protocol);
    }

    private void addIfActive(final List<PopulationBuilder> populations,
            final String name,
            final ChainBuilder chain) {

        int vus = config.vus(name);
        if (vus > 0) {
            // The scenario itself must terminate: closed injection only stops adding users,
            // it does not interrupt a forever loop. Using during() makes the run end on time.
            populations.add(scenario(name)
                    .during(config.duration()).on(chain)
                    .injectClosed(constantConcurrentUsers(vus).during(config.duration())));
        }
    }
}
