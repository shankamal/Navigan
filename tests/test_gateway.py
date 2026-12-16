"""Check API authorization and cross-stack wiring against the public contract."""

import json
from pathlib import Path
import tomllib
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gateway_sam_contract", ROOT / "scripts/generate-sam-contract.py")
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


def templates():
    return tuple(generator.load_template(ROOT / path) for path in (
        'infrastructure/template.yaml',
        'infrastructure/shared/template.yaml',
        'infrastructure/modules/customer-management/template.yaml',
        'infrastructure/modules/migration-management/template.yaml',
    ))


def test_gateway_exposes_every_documented_operation_with_authentication():
    _, shared, module, _ = templates()
    contract = json.loads((ROOT / 'docs/openapi.json').read_text())
    expected = {f'{method.upper()} {path}' for path, methods in contract['paths'].items() for method in methods}
    routes = [r['Properties'] for r in module['Resources'].values() if r['Type'] == 'AWS::ApiGatewayV2::Route']
    assert {p['RouteKey'] for p in routes} == expected
    assert len(expected) == 19
    for environment, condition in (("dev", "IsDev"), ("prod", "IsProd")):
        active = [r['Properties']['RouteKey'] for r in module['Resources'].values()
                  if r['Type'] == 'AWS::ApiGatewayV2::Route' and r.get('Condition') in (None, condition)]
        assert len(active) == len(set(active)) == 19, environment
        assert set(active) == expected
    for props in routes:
        assert props['ApiId'] == {'Ref': 'ApiId'}
        assert props['AuthorizationType'] == 'JWT'
        assert props['AuthorizerId'] == {'Ref': 'AuthorizerId'}
        assert props['AuthorizationScopes'] == [{'Ref': 'JwtScope'}]
        assert props['Target'] == {'Fn::Join': ['/', ['integrations', {'Ref': 'CustomerIntegration'}]]}
    integration = module['Resources']['CustomerIntegration']['Properties']
    assert integration['IntegrationUri'] == {'Fn::GetAtt': ['CustomerFunction', 'Arn']}
    assert integration['PayloadFormatVersion'] == '2.0'
    assert integration['TimeoutInMillis'] == 29000
    assert integration['IntegrationType'] == 'AWS_PROXY'
    authorizer = shared['Resources']['EnterpriseJwt']['Properties']
    assert authorizer['AuthorizerType'] == 'JWT'
    assert authorizer['JwtConfiguration'] == {'Issuer': {'Ref': 'JwtIssuer'}, 'Audience': [{'Ref': 'JwtAudience'}]}
    assert shared['Resources']['ApiStage']['Properties']['AutoDeploy'] is True
    permission = module['Resources']['CustomerInvokePermission']['Properties']
    assert permission['Principal'] == 'apigateway.amazonaws.com'
    assert permission['SourceAccount'] == {'Ref': 'AWS::AccountId'}
    assert permission['SourceArn']['Fn::Sub'].endswith('${ApiId}/v1/*/api/v1/customers*')


def test_parent_passes_all_required_child_parameters_and_outputs():
    parent, shared, module, migration = templates()
    assert set(parent['Resources']) == {
        'SharedPlatform',
        'CustomerManagement',
        'EnvironmentManagement',
        'ClusterManagement',
        'MigrationManagement',
        'AccessManagement',
    }
    for name, child in [
        ('SharedPlatform', shared),
        ('CustomerManagement', module),
        ('MigrationManagement', migration),
    ]:
        app = parent['Resources'][name]
        assert app['Type'] == 'AWS::Serverless::Application'
        assert (ROOT / 'infrastructure' / app['Properties']['Location']).is_file()
        supplied = app['Properties']['Parameters']
        assert set(supplied) <= set(child['Parameters'])
        assert {key for key, value in child['Parameters'].items() if 'Default' not in value} <= set(supplied)
        for value in supplied.values():
            if 'Ref' in value:
                assert value['Ref'] in parent['Parameters']
            elif 'Fn::GetAtt' in value:
                stack, output = value['Fn::GetAtt']
                assert stack == 'SharedPlatform'
                assert output.removeprefix('Outputs.') in shared['Outputs']
    supplied = parent['Resources']['CustomerManagement']['Properties']['Parameters']
    for name in ['PrivateSubnetIds', 'LambdaSecurityGroupIds']:
        assert supplied[name] == {'Fn::Join': [',', {'Ref': name}]}
    code = ROOT / 'infrastructure/modules/customer-management' / module['Globals']['Function']['CodeUri']
    assert (code / 'requirements.txt').is_file()
    assert (code / 'navigan/modules/customer_management/handler.py').is_file()
    assert module['Globals']['Function']['Runtime'] == 'python3.12'
    assert module['Globals']['Function']['Architectures'] == ['x86_64']
    assert sum(r['Type'] == 'AWS::ApiGatewayV2::Api' for r in shared['Resources'].values()) == 1
    assert not any(r['Type'] in ['AWS::ApiGatewayV2::Api', 'AWS::Serverless::HttpApi'] for r in module['Resources'].values())
    publisher = module['Resources']['OutboxPublisher']['Properties']
    assert publisher['Environment']['Variables']['EVENT_BUS_NAME'] == {'Ref': 'EventBusName'}
    assert publisher['Events']['Poll']['Properties']['Enabled'] == {'Fn::If': ['PublishOutbox', True, False]}
    assert module['Resources']['NotificationRule']['Properties']['EventBusName'] == {'Ref': 'EventBusName'}


def test_sam_config_builds_parent_and_deploys_built_nested_templates():
    config = tomllib.loads((ROOT / 'samconfig.toml').read_text())
    assert config['version'] == 0.1
    env = config['default']
    assert (ROOT / env['build']['parameters']['template_file']).is_file()
    assert env['build']['parameters']['use_container'] is True
    deploy = env['deploy']['parameters']
    assert deploy['template_file'] == '.aws-sam/build/template.yaml'
    assert {'CAPABILITY_NAMED_IAM', 'CAPABILITY_AUTO_EXPAND'} <= set(deploy['capabilities'].split())
    assert deploy['confirm_changeset'] is True



def test_migration_routes_require_jwt_scope_and_least_privilege():
    _, _, _, migration = templates()
    routes = {
        resource["Properties"]["RouteKey"]: resource["Properties"]
        for resource in migration["Resources"].values()
        if resource["Type"] == "AWS::ApiGatewayV2::Route"
    }

    human_routes = {
        key: route
        for key, route in routes.items()
        if key.startswith("GET /api/v1/migrations")
        or key.startswith("POST /api/v1/migrations")
        or key.startswith("PUT /api/v1/migrations")
    }
    plan = "/api/v1/migrations/{migrationId}/validation-plans"
    plan_item = plan + "/{validationPlanId}"
    validation_routes = {f"GET {plan}", f"POST {plan}", f"GET {plan_item}",
                         *(f"POST {plan_item}/{action}" for action in ("submit", "approve", "execute", "cancel", "staging-preflight",
                          "staging-submit", "staging-approve", "staging-execute", "staging-cancel", "staging-verify"))}
    assert set(human_routes) == {
        *validation_routes,
        "POST /api/v1/migrations",
        "GET /api/v1/migrations",
        "GET /api/v1/migrations/{migrationId}",
        "GET /api/v1/migrations/{migrationId}/source-catalogue",
        "GET /api/v1/migrations/{migrationId}/source-inventory",
        "GET /api/v1/migrations/{migrationId}/assessment",
        "GET /api/v1/migrations/{migrationId}/target-assessment",
        "POST /api/v1/migrations/{migrationId}/target-assessment",
        "GET /api/v1/migrations/{migrationId}/target-compatibility",
        "PUT /api/v1/migrations/{migrationId}",
        "GET /api/v1/migrations/{migrationId}/deployment-evidence",
        "POST /api/v1/migrations/{migrationId}/deployment-evidence",
        "GET /api/v1/migrations/{migrationId}/artifact-workspaces",
        "POST /api/v1/migrations/{migrationId}/artifact-workspaces",
        "GET /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}",
        "POST /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}/collection-jobs",
        "POST /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}/exports",
        *{
            f"POST /api/v1/migrations/{{migrationId}}/{action}"
            for action in (
                "discover", "assess", "submit", "review",
                "approve", "reject", "cancel",
            )
        },
    }
    assert (
        "POST /api/v1/migrations/{migrationId}/assess"
        in human_routes
    )

    for resource in migration["Resources"].values():
        if resource["Type"] == "AWS::ApiGatewayV2::Route" and resource["Properties"]["RouteKey"] in validation_routes:
            assert resource["Condition"] == "IsDev"
            assert resource["Properties"]["Target"] == {"Fn::Join": ["/", ["integrations", {"Ref": "MigrationIntegration"}]]}
    for route in human_routes.values():
        assert route["AuthorizationType"] == "JWT"
        assert route["AuthorizerId"] == {"Ref": "AuthorizerId"}
        assert route["AuthorizationScopes"] == [{"Ref": "JwtScope"}]

    source_cluster_routes = {
        key: route
        for key, route in routes.items()
        if "/api/v1/source-clusters" in key
    }
    assert set(source_cluster_routes) == {
        "POST /api/v1/source-clusters",
        "GET /api/v1/source-clusters",
        "GET /api/v1/source-clusters/{sourceClusterId}",
        "PUT /api/v1/source-clusters/{sourceClusterId}",
        "GET /api/v1/source-clusters/{sourceClusterId}/deployment-sources",
        "PUT /api/v1/source-clusters/{sourceClusterId}/deployment-sources",
        (
            "POST /api/v1/source-clusters/"
            "{sourceClusterId}/enrollments"
        ),
        "POST /api/v1/source-clusters/{sourceClusterId}/install",
    }
    for route in source_cluster_routes.values():
        assert route["AuthorizationType"] == "JWT"
        assert route["AuthorizerId"] == {"Ref": "AuthorizerId"}
        assert route["AuthorizationScopes"] == [{"Ref": "JwtScope"}]

    connector_routes = {
        key: route
        for key, route in routes.items()
        if "/api/v1/migration-connectors/" in key
    }
    assert set(connector_routes) == {
        "GET /api/v1/migration-connectors/{connectorId}/assignment",
        "POST /api/v1/migration-connectors/{connectorId}/inventory",
        "POST /api/v1/migration-connectors/{connectorId}/source-inventory",
    }
    for connector_route in connector_routes.values():
        assert connector_route["AuthorizationType"] == "NONE"
        assert "AuthorizerId" not in connector_route
        assert "AuthorizationScopes" not in connector_route

    source_connector_routes = {
        key: route
        for key, route in routes.items()
        if "/api/v1/source-connectors" in key
    }
    assert set(source_connector_routes) == {
        "POST /api/v1/source-connectors/enroll",
        "GET /api/v1/source-connectors/{connectorId}/assignment",
        "POST /api/v1/source-connectors/{connectorId}/inventory",
        (
            "POST /api/v1/source-connectors/"
            "{connectorId}/source-inventory"
        ),
    }
    for connector_route in source_connector_routes.values():
        assert connector_route["AuthorizationType"] == "NONE"
        assert "AuthorizerId" not in connector_route
        assert "AuthorizationScopes" not in connector_route

    for function_name in (
        "MigrationFunction",
        "MigrationConnectorFunction",
    ):
        policies = migration["Resources"][function_name]["Properties"][
            "Policies"
        ]
        assert policies[0] == "AWSLambdaVPCAccessExecutionRole"

        statements = policies[1]["Statement"]
        actions = {action for statement in statements for action in (
            statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        )}
        expected_actions = {
            "secretsmanager:GetSecretValue",
            "kms:Decrypt",
        }
        if function_name == "MigrationFunction":
            expected_actions.add("sts:AssumeRole")
            expected_actions.update({"secretsmanager:CreateSecret", "secretsmanager:PutSecretValue"})
            assume_role = next(
                statement
                for statement in statements
                if statement["Action"] == "sts:AssumeRole"
            )
            assert assume_role["Resource"] == "arn:aws:iam::*:role/navigan-source-discovery/*"
            connection_secrets = next(s for s in statements if isinstance(s['Action'], list))
            assert connection_secrets['Resource'] == {'Fn::Sub':
                'arn:${AWS::Partition}:secretsmanager:${AWS::Region}:${AWS::AccountId}:secret:navigan/source-connections/*'}

        assert actions == expected_actions
    delivery = migration['Resources']['MigrationDeliveryRolePolicy']
    assert delivery['Condition'] == 'MigrationDeliveryRoleConfigured'
    assert delivery['Properties']['PolicyDocument']['Statement'][0]['Resource'] == {'Ref': 'SourceConnectorDeliveryRoleArn'}
