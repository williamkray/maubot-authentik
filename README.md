> **This project has moved.** Its home is now <https://git.mssj.me/jobmachine/maubot-authentik>. This GitHub repository is a mirror of that one; please go there for the latest code and releases.

this is a [maubot](https://github.com/maubot/maubot) plugin which interacts with Authentik APIs to manage invitations
via your pre-configured invitation enrollment flow. if you do not know what that means, this bot is not for you.

modify the config to point to your authentik deployment, generate and include an admin user API token to authenticate, let it rip.

note: you MUST include the flow UUID you want to associate with your invitation generation. in order to find this:

1. create a temporary invitation in the Authentic admin interface using the correct flow
2. open the API panel, and then click the link to browse the API Browser interface
3. run a GET on the /stages/invitation/invitations/ endpoint to view the details of your temporary invitation, you will
   find your flow UUID in the `response['results']['flow']` path.

there may be a simpler way to do this, but this worked for me.

once your bot is running, simply use the command

    !sso invite John Doe

to generate an invitation link with some generic text you can copy-paste when sharing it with your invitee!

to list all outstanding invitation links:

    !sso list

## group management

the bot can add and remove users from authentik groups:

    !sso group add <user> <group>
    !sso group remove <user> <group>
    !sso group list           # list the groups the bot is allowed to manage
    !sso group list <group>   # list members of a group

`<user>` is an authentik username, or a matrix ID on the bot's own homeserver (e.g. `@bob:example.com`), in which
case the localpart (`bob`) is used as the authentik username. matrix IDs from other homeservers are rejected. `<group>` is everything after the user, so group names with spaces work as-is.

group management is **off by default**. to enable it, set both of these in the config:

- `group_admins`: matrix users allowed to run group commands (independent of `allowed_users`)
- `manageable_groups`: the authentik groups the bot may touch. anything else is refused, so the bot can't be used to
  grant itself admin rights. keep privileged groups out of this list! as a backstop, the bot also refuses to add
  anyone to a group that is, or inherits from, a superuser group.

the admin token needs permission to view users/groups and to change group membership.

## web endpoint

this bot now also includes a web endpoint for users to use instead of having to remember a bot command! it is assumed that the maubot instance running this bot is behind Authentik forwardauth proxy, and is correctly passing headers to the web endpoint. if you set that up, you can safely enable the web endpoint in this plugin's config.

the web endpoint `/generate` can be found at the plugin path defined in your maubot config. by default this will be:

    https://<yourpublicendpoint.tld>/_matrix/maubot/plugin/<yourbotinstance>/generate