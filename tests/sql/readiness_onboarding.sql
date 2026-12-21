-- Disposable DB. Called in an isolated transaction after 043 and role bootstrap.
CREATE ROLE demo_install LOGIN IN ROLE navigan_readiness_installer;
CREATE ROLE demo_inspect LOGIN IN ROLE navigan_readiness_inspector;
CREATE ROLE demo_validate LOGIN IN ROLE navigan_scoped_validator;
CREATE ROLE demo_preflight LOGIN IN ROLE navigan_scoped_staging_preflight;
INSERT INTO customer_management.customers(customer_id,onboarding_request_id,name,status,created_by)
VALUES ('C93','onboarding93','Scope test','ACTIVE','test');
INSERT INTO customer_management.customer_cloud_providers VALUES ('C93','AWS','test',now());
INSERT INTO environment_management.environments(environment_id,customer_id,provider_code,kubernetes_distribution,
 environment_name,environment_type,status,configuration_schema_version,created_by,approved_version)
VALUES ('E93','C93','AWS','EKS','Onboarding test','TEST','ACTIVE','1','test',1);
INSERT INTO environment_management.environment_versions(environment_id,version,snapshot,created_by)
VALUES ('E93',1,'{"configuration":{"account":{"accountId":"111111111111"},"location":{"region":"ap-south-1"}}}','test');
INSERT INTO cluster_management.clusters(cluster_id,customer_id,environment_id,environment_approved_version,platform,
 cluster_name,provisioning_role_arn,external_id_secret_arn,terraform_module_version,terraform_state_key,
 status,created_by,updated_by,workflow)
SELECT 'CLU-'||repeat(i::text,32),'C93','E93',1,'EKS','test'||i,'arn:aws:iam::111111111111:role/deployer','test','1',
 'customers/C93/environments/E93/clusters/test'||i||'/terraform.tfstate',
 CASE WHEN i=2 THEN 'STOPPED' ELSE 'ACTIVE' END,'test','test',
 CASE i WHEN 3 THEN '{"ownershipStatus":"ARCHIVED"}'::jsonb WHEN 4 THEN '{"ownershipStatus":"IMPORTED"}'::jsonb ELSE '{}'::jsonb END
FROM generate_series(1,4) i;
SET search_path=migration_management,public;
INSERT INTO readiness_domains VALUES ('demo_inspect','C93','111111111111','ap-south-1');
INSERT INTO onboarding_policies(environment_id,approved_version,customer_id,account_id,region,installer,inspector_role,
 installer_role,namespaces,repositories,managed,approval)
VALUES ('E93',1,'C93','111111111111','ap-south-1','demo_install','arn:aws:iam::111111111111:role/inspect',
 'arn:aws:iam::111111111111:role/install','{orders}','{111111111111.dkr.ecr.ap-south-1.amazonaws.com/orders/api}',true,'policy-test');
INSERT INTO onboarding_slots(worker,secret_arn,environment_id,kind)
VALUES ('demo_validate','arn:aws:secretsmanager:ap-south-1:111111111111:secret:validate','E93','admission'),
 ('demo_preflight','arn:aws:secretsmanager:ap-south-1:111111111111:secret:preflight','E93','preflight');
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN ASSERT NOT EXISTS(SELECT FROM onboarding_scan()); END $$;
RESET SESSION AUTHORIZATION;
UPDATE onboarding_policies SET enabled=true WHERE environment_id='E93';
SET SESSION AUTHORIZATION demo_install;
DO $$ DECLARE id text:='CLU-'||repeat('1',32); p jsonb; prefix text:='arn:aws:iam::111111111111:role/ng-'||id;
BEGIN
 ASSERT (SELECT array_agg(x) FROM onboarding_scan() x)=ARRAY[id];
 ASSERT NOT has_table_privilege(session_user,'migration_management.onboarding_policies','UPDATE');
 ASSERT NOT has_function_privilege(session_user,'migration_management.finish_readiness_check(uuid,boolean)','EXECUTE');
 ASSERT NOT has_function_privilege(session_user,'migration_management.attest_target_validator(text,bigint,text[],text)','EXECUTE');
 p:=onboarding_plan(id,false);
 ASSERT p->'admission'->>'status'='NEW';
END $$;
RESET SESSION AUTHORIZATION;
DO $$ BEGIN ASSERT NOT EXISTS(SELECT FROM onboarding_slots WHERE target IS NOT NULL); END $$;
SET SESSION AUTHORIZATION demo_install;
DO $$ DECLARE id text:='CLU-'||repeat('1',32); p jsonb; prefix text:='arn:aws:iam::111111111111:role/ng-'||id;
BEGIN
 p:=onboarding_plan(id,true);
 BEGIN
   PERFORM onboarding_register(id,'stale',prefix||'-a-worker',prefix||'-p-worker');
   RAISE EXCEPTION 'expected denial';
 EXCEPTION WHEN raise_exception THEN ASSERT SQLERRM='ONBOARDING_CHANGED'; END;
 ASSERT onboarding_register(id,p->>'policy_key',prefix||'-a-worker',prefix||'-p-worker')=2;
 ASSERT onboarding_register(id,p->>'policy_key',prefix||'-a-worker',prefix||'-p-worker')=0;
END $$;
RESET SESSION AUTHORIZATION;
DO $$ BEGIN ASSERT (SELECT count(*) FROM initial_readiness_bindings WHERE target='CLU-'||repeat('1',32))=2; END $$;
UPDATE onboarding_policies SET enabled=false WHERE environment_id='E93';
SET SESSION AUTHORIZATION demo_validate;
DO $$ BEGIN ASSERT worker_readiness_request('CLU-'||repeat('1',32),'admission') IS NULL; END $$;
RESET SESSION AUTHORIZATION;
UPDATE onboarding_policies SET enabled=true WHERE environment_id='E93';
SET SESSION AUTHORIZATION demo_validate;
DO $$ DECLARE id text:='CLU-'||repeat('1',32); probe uuid;
BEGIN
 ASSERT worker_readiness_request(id,'preflight') IS NULL;
 probe:=(worker_readiness_request(id,'admission')->>'challenge')::uuid;
 ASSERT probe IS NOT NULL AND record_worker_probe(probe,true);
 ASSERT NOT record_worker_probe(probe,true);
END $$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION demo_preflight;
DO $$ DECLARE id text:='CLU-'||repeat('1',32); probe uuid;
BEGIN
 probe:=(worker_readiness_request(id,'preflight')->>'challenge')::uuid;
 ASSERT probe IS NOT NULL AND record_worker_probe(probe,true);
END $$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION demo_inspect;
DO $$ DECLARE item jsonb; n integer:=0;
BEGIN
 FOR item IN SELECT * FROM pending_readiness_checks() LOOP
   ASSERT item->>'state'='INSPECT';
   ASSERT finish_readiness_check((item->>'challenge')::uuid,true);
   n:=n+1;
 END LOOP;
 ASSERT n=2;
 ASSERT NOT EXISTS(SELECT FROM pending_readiness_checks());
END $$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION demo_validate;
DO $$ BEGIN ASSERT (SELECT scoped_validator_heartbeat(revision,binding_digest) FROM scoped_validator_registration()); END $$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION demo_preflight;
SELECT * FROM staging_verification_claim();
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION demo_inspect;
DO $$ BEGIN ASSERT (SELECT count(*) FROM pending_readiness_checks() x WHERE x->>'state'='VERIFIED')=2;
 ASSERT (SELECT count(*) FROM start_readiness_cycle() WHERE state='CURRENT')=2; END $$;
RESET SESSION AUTHORIZATION;
-- Adding an authorized import cannot alter an unrelated managed target's policy key.
UPDATE onboarding_policies SET explicit_targets=ARRAY['CLU-'||repeat('4',32)] WHERE environment_id='E93';
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN
 ASSERT (SELECT count(*) FROM onboarding_scan())=2;
 ASSERT onboarding_plan('CLU-'||repeat('1',32),true)->'admission'->>'status'='ENABLED';
END $$;
RESET SESSION AUTHORIZATION;
UPDATE onboarding_policies SET explicit_targets='{}' WHERE environment_id='E93';
UPDATE environment_management.environments SET status='SUSPENDED' WHERE environment_id='E93';
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN ASSERT NOT EXISTS(SELECT FROM onboarding_scan()); END $$;
RESET SESSION AUTHORIZATION;
UPDATE environment_management.environments SET status='ACTIVE' WHERE environment_id='E93';
INSERT INTO migrations(migration_id,customer_id,name,source_platform,target_platform,created_by,updated_by)
 VALUES ('MIG-93','C93','Busy target','EKS','EKS','test','test');
INSERT INTO validation_plans(plan_id,migration_id,target_platform,context,context_digest,created_by)
 VALUES ('VAL-'||repeat('a',32),'MIG-93','EKS',jsonb_build_object('targetClusterId','CLU-'||repeat('1',32)),repeat('a',64),'test');
INSERT INTO validation_jobs(job_id,plan_id,plan_digest,status,deadline)
 VALUES ('RUN-'||repeat('b',32),'VAL-'||repeat('a',32),repeat('a',64),'QUEUED',now()+interval '1 hour');
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN
 BEGIN
  PERFORM onboarding_plan('CLU-'||repeat('1',32),true);
  RAISE EXCEPTION 'expected busy';
 EXCEPTION WHEN raise_exception THEN ASSERT SQLERRM='ONBOARDING_BUSY'; END;
END $$;
RESET SESSION AUTHORIZATION;
DO $$ BEGIN ASSERT (SELECT status FROM validation_jobs WHERE job_id='RUN-'||repeat('b',32))='QUEUED'; END $$;
UPDATE cluster_management.clusters SET status='ACTIVE' WHERE cluster_id='CLU-'||repeat('2',32);
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN
 ASSERT (SELECT count(*) FROM onboarding_scan())=2;
 BEGIN
   PERFORM onboarding_plan('CLU-'||repeat('2',32),true);
   RAISE EXCEPTION 'expected capacity';
 EXCEPTION WHEN raise_exception THEN ASSERT SQLERRM='ONBOARDING_CAPACITY'; END;
END $$;
RESET SESSION AUTHORIZATION;
SELECT disable_target_validator('CLU-'||repeat('1',32),1);
SET SESSION AUTHORIZATION demo_install;
DO $$ BEGIN ASSERT NOT EXISTS(SELECT FROM onboarding_scan() t WHERE t='CLU-'||repeat('1',32)); END $$;
RESET SESSION AUTHORIZATION;
