BEGIN;
CREATE TABLE migration_management.validation_plans (
 plan_id varchar(40) PRIMARY KEY CHECK(plan_id ~ '^VAL-[a-f0-9]{32}$'),
 migration_id varchar(50) NOT NULL REFERENCES migration_management.migrations(migration_id),
 target_platform varchar(40) NOT NULL,
 version bigint NOT NULL DEFAULT 1 CHECK(version>0),
 status varchar(30) NOT NULL DEFAULT 'DRAFT' CHECK(status IN ('DRAFT','SUBMITTED','APPROVED','QUEUED','CANCELLED','COMPLETED','FAILED','CLEANUP_REQUIRED')),
 context jsonb NOT NULL CHECK(jsonb_typeof(context)='object'),
 context_digest char(64) NOT NULL CHECK(context_digest ~ '^[a-f0-9]{64}$'),
 prepared_plan jsonb CHECK(prepared_plan IS NULL OR jsonb_typeof(prepared_plan)='object'),
 plan_digest char(64) CHECK(plan_digest ~ '^[a-f0-9]{64}$'),
 approved_plan_digest char(64) CHECK(approved_plan_digest ~ '^[a-f0-9]{64}$'),
 created_by varchar(100) NOT NULL,
 submitted_by varchar(100),
 approved_by varchar(100),
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK((prepared_plan IS NULL) = (plan_digest IS NULL)),
 CHECK(status NOT IN ('SUBMITTED','APPROVED','QUEUED','COMPLETED') OR (plan_digest IS NOT NULL AND submitted_by IS NOT NULL)),
 CHECK(status NOT IN ('APPROVED','QUEUED','COMPLETED') OR (approved_by IS NOT NULL AND approved_plan_digest IS NOT NULL AND approved_plan_digest=plan_digest AND approved_by<>created_by AND approved_by<>submitted_by))
);
CREATE INDEX validation_plans_migration ON migration_management.validation_plans(migration_id,created_at DESC);
CREATE TABLE migration_management.validation_jobs (
 job_id varchar(40) PRIMARY KEY CHECK(job_id ~ '^RUN-[a-f0-9]{32}$'),
 plan_id varchar(40) NOT NULL UNIQUE REFERENCES migration_management.validation_plans(plan_id),
 plan_digest char(64) NOT NULL CHECK(plan_digest ~ '^[a-f0-9]{64}$'),
 status varchar(30) NOT NULL CHECK(status IN ('QUEUED','RUNNING','CANCEL_REQUESTED','CLEANUP_REQUIRED','COMPLETED','FAILED','CANCELLED')),
 deadline timestamptz NOT NULL,
 lease_token varchar(32),
 lease_until timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK(deadline>created_at),
 CHECK(status<>'RUNNING' OR (lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX validation_jobs_claim ON migration_management.validation_jobs(status,deadline,created_at);
REVOKE ALL ON migration_management.validation_plans,migration_management.validation_jobs FROM PUBLIC;
COMMIT;
