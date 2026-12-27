data "aws_partition" "current" {}

locals {
  partition  = data.aws_partition.current.partition
  account    = var.customer_account_id
  iam_prefix = "arn:${local.partition}:iam::${local.account}:role/"
  ecs_prefix = "arn:${local.partition}:ecs:${var.region}:${local.account}"
  eks_prefix = "arn:${local.partition}:eks:${var.region}:${local.account}"
  secret_arn = "arn:${local.partition}:secretsmanager:${var.region}:${local.account}:secret:navigan/connectors/CLU-*/KCC-*"
  task_name  = "NaviganBootstrapTaskRole-${var.region}"
  exec_name  = "NaviganBootstrapExecutionRole-${var.region}"
  entry_arn  = "${local.eks_prefix}:access-entry/*/role/${local.account}/${local.task_name}/*"
  image      = regex("^([0-9]{12})\\.dkr\\.ecr\\.([a-z0-9-]+)\\.amazonaws\\.com(\\.cn)?/([a-z0-9/_-]+)@sha256:[a-f0-9]{64}$", var.installer_image)
  image_arn  = "arn:${local.partition}:ecr:${local.image[1]}:${local.image[0]}:repository/${local.image[3]}"
  tags = {
    ManagedBy         = "Navigan"
    NaviganCustomerId = var.customer_id
    Purpose           = "PlatformBootstrap"
  }
}

# New roles: never modify the existing provisioning, discovery, node, or
# CodeBuild installer roles. The exact same customer External ID binds access.
resource "aws_iam_role" "controller" {
  name                 = "NaviganBootstrapExecutorRole-${var.region}"
  permissions_boundary = var.permissions_boundary_arn
  tags                 = local.tags
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { AWS = sort(tolist(var.navigan_runtime_role_arns)) }
      Condition = { StringEquals = { "sts:ExternalId" = var.external_id } }
    }]
  })
}

locals {
  task_trust = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account }
        ArnLike      = { "aws:SourceArn" = "${local.ecs_prefix}:*" }
      }
    }]
  })
}

resource "aws_iam_role" "task" {
  name                 = local.task_name
  assume_role_policy   = local.task_trust
  permissions_boundary = var.permissions_boundary_arn
  tags                 = local.tags
}

resource "aws_iam_role" "execution" {
  name                 = local.exec_name
  assume_role_policy   = local.task_trust
  permissions_boundary = var.permissions_boundary_arn
  tags                 = local.tags
}

resource "aws_cloudwatch_log_group" "installer" {
  name              = "/navigan/bootstrap/fargate"
  retention_in_days = 14
  tags              = local.tags
}

resource "aws_iam_role_policy" "execution" {
  name = "PullInstallerImageAndWriteLogs"
  role = aws_iam_role.execution.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage"], Resource = local.image_arn },
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.installer.arn}:*" }
    ]
  })
}

resource "aws_iam_role_policy" "task" {
  name = "InstallPlatformConnector"
  role = aws_iam_role.task.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "eks:DescribeCluster", Resource = "${local.eks_prefix}:cluster/*" },
      { Effect = "Allow", Action = ["secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"], Resource = local.secret_arn },
      {
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = "arn:${local.partition}:kms:${var.region}:${local.account}:key/*"
        Condition = {
          StringEquals = { "kms:ViaService" = "secretsmanager.${var.region}.${data.aws_partition.current.dns_suffix}" }
          StringLike   = { "kms:EncryptionContext:SecretARN" = local.secret_arn }
        }
      }
    ]
  })
}

resource "aws_ecs_cluster" "installer" {
  name = "NaviganBootstrap"
  tags = local.tags
}

resource "aws_ecs_task_definition" "installer" {
  family                   = "NaviganPlatformBootstrap"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "2048"
  memory                   = "4096"
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  container_definitions = jsonencode([{
    name      = "bootstrap"
    image     = var.installer_image
    essential = true
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.installer.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "bootstrap"
      }
    }
  }])
  tags = local.tags
}

resource "aws_iam_role_policy" "controller" {
  name = "RunCustomerPlatformBootstrap"
  role = aws_iam_role.controller.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      # Status sessions cannot issue writes even though both Lambda callers
      # use this same customer role.
      {
        Effect    = "Deny"
        NotAction = ["ecs:DescribeTasks"]
        Resource  = "*"
        Condition = { StringLike = { "aws:userid" = "*:NaviganStatus-*" } }
      },
      { Effect = "Allow", Action = "ecs:DescribeTaskDefinition", Resource = "*" },
      {
        Effect    = "Allow"
        Action    = "ecs:RunTask"
        Resource  = "${local.ecs_prefix}:task-definition/NaviganPlatformBootstrap:*"
        Condition = { ArnEquals = { "ecs:cluster" = aws_ecs_cluster.installer.arn } }
      },
      { Effect = "Allow", Action = "ecs:DescribeTasks", Resource = "${local.ecs_prefix}:task/NaviganBootstrap/*" },
      {
        Effect    = "Allow"
        Action    = "iam:PassRole"
        Resource  = [aws_iam_role.task.arn, aws_iam_role.execution.arn]
        Condition = { StringEquals = { "iam:PassedToService" = "ecs-tasks.amazonaws.com" } }
      },
      { Effect = "Allow", Action = "eks:DescribeCluster", Resource = "${local.eks_prefix}:cluster/*" },
      { Effect = "Allow", Action = "eks:CreateAccessEntry", Resource = "${local.eks_prefix}:cluster/*", Condition = { ArnEquals = { "eks:principalArn" = aws_iam_role.task.arn } } },
      { Effect = "Allow", Action = ["eks:DescribeAccessEntry", "eks:ListAssociatedAccessPolicies", "eks:TagResource"], Resource = local.entry_arn },
      {
        Effect    = "Allow"
        Action    = "eks:AssociateAccessPolicy"
        Resource  = local.entry_arn
        Condition = { ArnEquals = { "eks:policyArn" = "arn:${local.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy" } }
      },
      { Effect = "Allow", Action = "ec2:DescribeSecurityGroups", Resource = "*" },
      { Effect = "Allow", Action = "ec2:AuthorizeSecurityGroupIngress", Resource = "arn:${local.partition}:ec2:${var.region}:${local.account}:security-group/*" },
      { Effect = "Allow", Action = ["secretsmanager:CreateSecret", "secretsmanager:TagResource", "secretsmanager:DeleteSecret"], Resource = local.secret_arn },
      {
        Effect   = "Allow"
        Action   = "kms:GenerateDataKey"
        Resource = "arn:${local.partition}:kms:${var.region}:${local.account}:key/*"
        Condition = {
          StringEquals = { "kms:ViaService" = "secretsmanager.${var.region}.${data.aws_partition.current.dns_suffix}" }
          StringLike   = { "kms:EncryptionContext:SecretARN" = local.secret_arn }
        }
      }
    ]
  })
}

# For a new VPC only. Existing approved groups are discovered/reused by
# ConnectorInstaller; no network, NAT gateway, or node replacement is needed.
resource "aws_security_group" "installer" {
  for_each    = var.vpc_ids
  name        = "NaviganFargateInstaller"
  description = "Outbound-only Navigan Fargate bootstrap installer"
  vpc_id      = each.value
  tags        = merge(local.tags, { Purpose = "PrivateClusterGitOpsBootstrap" })
}

resource "aws_vpc_security_group_egress_rule" "installer" {
  for_each          = aws_security_group.installer
  security_group_id = each.value.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

output "fargate_executor" {
  value = {
    executor         = "FARGATE"
    controllerArn    = aws_iam_role.controller.arn
    clusterArn       = aws_ecs_cluster.installer.arn
    taskDefinition   = aws_ecs_task_definition.installer.arn
    taskRoleArn      = aws_iam_role.task.arn
    executionRoleArn = aws_iam_role.execution.arn
    securityGroupIds = { for vpc, group in aws_security_group.installer : vpc => group.id }
  }
}
