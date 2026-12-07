###############################################################
# Tractus-X - EDC Management Console
#
# Copyright (c) 2026 ARENA2036 e.V.
# Copyright (c) 2026 Contributors to the Eclipse Foundation
#
# See the NOTICE file(s) distributed with this work for additional
# information regarding copyright ownership.
#
# This program and the accompanying materials are made available under the
# terms of the Apache License, Version 2.0 which is available at
# https://www.apache.org/licenses/LICENSE-2.0.
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.
#
# SPDX-License-Identifier: Apache-2.0
###############################################################
"""A provisioner acts for exactly the company it names, and only a provisioner may.

The Simple Data Exchanger onboards companies the Portal subscribes: its service
account deploys their connector and registry here, so it must be able to act for
a BPN that is not its own - and nobody else may.
"""
import asyncio

import pytest
import yaml
from fastapi.testclient import TestClient

from app import main
from app.api.dependencies import get_component_service, get_current_user
from app.auth import roles
from app.managers.edc_manager import EdcManager
from app.utils.errors import Forbidden
from app.utils.ownership import ComponentScope

COMPANY = "BPNL000000000ABC"
PROVISIONER = {"preferred_username": "service-account-sde", "roles": ("Provisioner",)}
ADMIN = {"preferred_username": "admin", "bpn": "BPNL0000000TEST", "roles": ("Admin",)}
READER = {"preferred_username": "reader", "bpn": "BPNL0000000TEST", "roles": ("User",)}


def test_a_provisioner_acts_for_the_named_company():
    scope = ComponentScope.for_user(PROVISIONER, " bpnl000000000abc ", may_act_for_others=True)
    assert scope.bpn == COMPANY


@pytest.mark.parametrize("user", [ADMIN, READER])
def test_nobody_else_may_name_a_company(user):
    with pytest.raises(Forbidden) as raised:
        ComponentScope.for_user(user, COMPANY, may_act_for_others=False)
    assert raised.value.code == "ON_BEHALF_NOT_ALLOWED"


@pytest.mark.parametrize("bpn", ["", "BPNS000000000001", "BPNL0001", "all"])
def test_the_named_company_must_be_a_bpnl(bpn):
    with pytest.raises(Forbidden) as raised:
        ComponentScope.for_user(PROVISIONER, bpn, may_act_for_others=True)
    assert raised.value.code == "ON_BEHALF_BPN_INVALID"


def test_a_provisioner_without_a_named_company_has_no_scope():
    with pytest.raises(Forbidden) as raised:
        ComponentScope.for_user(PROVISIONER, None, may_act_for_others=True)
    assert raised.value.code == "SESSION_BPN_MISSING"


def test_without_the_header_nothing_changes_for_users():
    assert ComponentScope.for_user(ADMIN).bpn == "BPNL0000000TEST"


def test_a_provisioner_may_write_a_reader_may_not():
    assert asyncio.run(roles.require_admin(PROVISIONER)) is PROVISIONER
    with pytest.raises(Forbidden):
        asyncio.run(roles.require_admin(READER))


class RecordingService:
    def __init__(self):
        self.scopes = []

    async def list_components(self, scope):
        self.scopes.append(scope.bpn)
        return []

    async def deploy(self, components, scope):
        self.scopes.append(scope.bpn)
        return [{"name": c.name, "bpn": scope.bpn} for c in components]


@pytest.fixture
def api():
    service = RecordingService()

    def client_for(user):
        main.app.dependency_overrides.update(
            {get_component_service: lambda: service, get_current_user: lambda: user}
        )
        main.app.dependency_overrides[roles.keycloak_openid.get_current_user] = lambda: user
        return TestClient(main.app)

    yield client_for, service
    main.app.dependency_overrides.clear()


def test_the_header_reaches_reads_and_deploys(api):
    client_for, service = api
    client = client_for(PROVISIONER)
    headers = {"X-On-Behalf-Of-Bpn": COMPANY}
    assert client.get("/api/components", headers=headers).status_code == 200
    deployed = client.post("/api/component", headers=headers,
                           json={"components": [{"type": "connector", "name": "abc-edc"}]})
    assert deployed.status_code == 200
    assert service.scopes == [COMPANY, COMPANY]


def test_an_admin_sending_the_header_is_refused(api):
    client_for, service = api
    response = client_for(ADMIN).get("/api/components", headers={"X-On-Behalf-Of-Bpn": COMPANY})
    assert response.status_code == 403
    assert response.json()["code"] == "ON_BEHALF_NOT_ALLOWED"
    assert service.scopes == []


@pytest.fixture(scope="module")
def manager():
    with open("config/configuration.yml") as file:
        config = yaml.safe_load(file)
    return EdcManager(config["connector"], config["dataspaceConfig"], config["components"])


REQUEST = {"name": "edc-1", "bpn": "BPNL000000000001", "db_name": "edc-1-db",
           "auth": {"db_username": "edc-1-user", "db_password": "secret"}}


@pytest.mark.parametrize("version", ["0.13.0", "0.12.2", "0.11.2"])
def test_a_given_management_api_key_replaces_the_template_key(manager, version):
    plan = manager.prepare_deployment("connector", {**REQUEST, "version": version,
                                                    "management_api_key": "k-123"})
    assert "error" not in plan, plan
    assert plan["values"]["controlplane"]["endpoints"]["management"]["authKey"] == "k-123"


@pytest.mark.parametrize("version", ["0.13.0", "0.12.2"])
def test_without_a_key_the_template_key_stays(manager, version):
    plan = manager.prepare_deployment("connector", {**REQUEST, "version": version})
    assert plan["values"]["controlplane"]["endpoints"]["management"]["authKey"] == "password"
