# AWS access for the development environment

Two policies give the identity that builds the development environment what it needs and no more. They assume the region `us-east-1`, the IAM user `service-commandline-user`, and that every resource the project creates has a name starting with `ucp-dev-fn`. The container build's environment, `ucp-dev`, has policies of its own in the other repository; these are separate and can sit beside them.

| File | Policy name | What it is | Attached to |
|---|---|---|---|
| `ucp-dev-fn-boundary.json` | `ucp-dev-fn-boundary` | The ceiling for any role the project creates | Nothing |
| `ucp-dev-fn-deployer.json` | `ucp-dev-fn-deployer` | What the deploying identity may do | The user `service-commandline-user` |

Each policy is named after its file, without `.json`. The deployer policy refers to the boundary by that exact name. For any other environment, `python infra/aws/stack.py --env NAME policies` writes the two files for its name, region and tag to `out/`.

## Both must be managed policies, not inline policies

An inline policy is one typed directly onto a user. It cannot be used here, for two reasons:

- All inline policies on one user share a limit of 2,048 characters. The deployer policy is about 4,000. A managed policy may be up to 6,144.
- AWS accepts only a managed policy as a permissions boundary.

## Steps for an AWS administrator

In the IAM console:

1. In the left menu choose **Policies** (not Users). Choose **Create policy**, then the **JSON** tab. Paste the contents of `ucp-dev-fn-boundary.json`. Choose Next, enter the name `ucp-dev-fn-boundary`, and create it. Attach it to nothing.
2. Again under **Policies**, **Create policy**, **JSON**. Paste `ucp-dev-fn-deployer.json`. Name it `ucp-dev-fn-deployer` and create it.
3. Now go to **Users**, open `service-commandline-user`, choose **Add permissions**, then **Attach policies directly**. Search for `ucp-dev-fn-deployer`, tick it, and add it.

Or from a command line with administrator rights, run from this folder:

```
aws iam create-policy --policy-name ucp-dev-fn-boundary --policy-document file://ucp-dev-fn-boundary.json
aws iam create-policy --policy-name ucp-dev-fn-deployer --policy-document file://ucp-dev-fn-deployer.json
aws iam attach-user-policy --user-name service-commandline-user --policy-arn arn:aws:iam::<account-id>:policy/ucp-dev-fn-deployer
```

Then, as `service-commandline-user`, run `bash verify-access.sh`. It creates nothing. It asks IAM to evaluate fifteen actions that must be allowed and eight that must be refused.

## Updating a policy after a change to its file

The deploying user cannot change its own policy, by design. An administrator publishes the file as the policy's new default version.

In the IAM console: **Policies**, open the policy, choose **Edit**, then the **JSON** tab, paste the whole file, choose **Next**, then **Save changes**.

Or, with administrator rights, from this folder:

```
aws iam create-policy-version --policy-arn arn:aws:iam::<account-id>:policy/ucp-dev-fn-deployer --policy-document file://ucp-dev-fn-deployer.json --set-as-default
```

A policy keeps at most five versions. If AWS refuses because five exist, first delete the oldest version that is not the default:

```
aws iam list-policy-versions --policy-arn arn:aws:iam::<account-id>:policy/ucp-dev-fn-deployer
aws iam delete-policy-version --policy-arn arn:aws:iam::<account-id>:policy/ucp-dev-fn-deployer --version-id v1
```

Then, as `service-commandline-user`, run `bash verify-access.sh` again.

## What the deployer policy allows

| Statement | In plain words |
|---|---|
| `ReadForPlanning` | Read-only listing and describing, so the infrastructure tool can compare what exists with what is wanted. |
| `ProjectNamedResources` | Full control of the functions, the database, logs, secrets, storage buckets and alarms, but only those whose names start with `ucp-dev-fn`. |
| `WebAdapterLayer` | Use the AWS Lambda Web Adapter, a layer AWS publishes, which runs the app's web server inside a function. |
| `ContentDelivery` | CloudFront, which serves the loader, the chat and the console over HTTPS and alone may call the functions. |
| `FileScan` | Turn on GuardDuty's malware scan for the bucket that holds attached files, in `us-east-1` only. |
| `ConsoleSignInPoolCreate`, `ConsoleSignInProjectPools`, `ConsoleSignInLookups` | The Cognito pool administrators sign in with, by the project's tags. |
| `ProjectRolesReadAndTidy` | Read, tag and delete roles whose names start with `ucp-dev-fn-`. |
| `ProjectRolesMustCarryBoundary` | Create such roles and set their permissions, but only if the role carries the `ucp-dev-fn-boundary` ceiling. |
| `PassProjectRoles` | Hand those roles to Lambda and to GuardDuty's scan, and to nothing else. |
| `ServiceLinkedRoles` | Let AWS create its own standard role for the database. |
| `DatabaseSignIn` | Sign in to the project's database as the application's user with a short-lived token, to look into a problem from the build machine. The boundary carries the same statement, which the functions' roles need. |
| `SpeechInTheDeploymentsRegion` | Voice (M11): have Polly read text aloud and Transcribe hear speech, in `us-east-1` only, so a developer can try voice from the build machine (`UCP_SPEECH=aws`). The boundary carries the same statement, which the chat function's role needs. |
| `GitHubSignIn` | Register GitHub as a sign-in source, so the build pipeline can deploy without stored access keys. |
| `InspectOwnAccess` | Let this user read its own permissions and run the verification script. |
| `ReadProjectPolicies` | Read these two policies. |

## What the boundary allows a role the project creates

Writing the project's own logs, reading its secrets, its buckets, updating and calling its functions (the pipeline's role), signing in to the database as the application's user, speech in the region, and the one rule GuardDuty's scan manages to hear of new files. Nothing in it can change IAM.

## What the deployer policy does not allow

- IAM users, groups, access keys or managed policies.
- Any role without the boundary, or any role not named `ucp-dev-fn-*`. This closes the usual route to wider access: a role the project creates can never do more than the boundary allows.
- Other teams' buckets, secrets, databases, functions or log groups. The policy matches by name.
- Regional services outside `us-east-1`.
- Networks, load balancers, containers and registries: this build has none.
- A web application firewall, certificates for our own web addresses, DNS, and scheduled jobs. These are not needed for the base version and will come as a small addition.

## Limits to know

- CloudFront and GuardDuty's scan cannot be limited by name. This identity could change other CloudFront distributions and other malware protection plans in the same account. If the account hosts other systems, a separate account for this project is the cleaner answer.
- The policies could not be run through AWS's own policy checker from the build machine, because its current identity may not call it. The IAM console checks the JSON when it is pasted.
- Production in London needs its own copy with the region and the name prefix changed: `stack.py policies` writes it.
