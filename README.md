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

## avatar proxy

the plugin can serve matrix profile pictures to authentik, so users get their matrix avatar in authentik. the route
`GET|HEAD <plugin path>/avatar/<username>` maps the username to `@<username>:<homeserver>`, reads that user's public
matrix profile, fetches a 96x96 thumbnail of the `avatar_url` through the (authenticated) media API using the bot's
access token, and returns it. it answers only `200` with an `image/*` body, or `404` (no avatar, unknown user, disabled,
bad username, anything that went wrong). this matters, see below.

config keys (all independent of `serve_web`; the route needs no `X-authentik-username` header):

- `serve_avatars`: `false` by default. while `false` the route answers 404.
- `avatar_homeserver`: the homeserver server name (e.g. `example.com`). users are looked up as `@<username>:<this>` and
  only `mxc://` avatars hosted on that same server are fetched. leave empty to use the bot's own homeserver.
- `avatar_token`: optional shared secret. when set, the url becomes `<plugin path>/avatar/<avatar_token>/<username>` and
  the plain `/avatar/<username>` form answers 404 (a wrong or missing token is just another 404, never a 403). it keeps
  crawlers and casual scrapers out, nothing more: browsers load the url themselves, so anyone who can see the avatars in
  authentik can see the token. the plugin itself never logs it, but it appears in the request path, so it ends up in maubot's own access log and in your reverse proxy's access log. use a long random string (letters, digits, `-`, `_`;
  e.g. `openssl rand -hex 16`), keep it in quotes in the config (yaml reads an unquoted `12e45` as a number, and the plugin logs a warning when the value isn't a string), and rotate it by changing both this setting and the authentik avatar setting.

the route is public: anyone can fetch the avatar of any user by username (and token, if you set one), so only enable
it if that is acceptable. it
only works when the matrix profile is readable without authentication. responses are cached in memory (5 minutes for
avatars, 1 minute for misses) and size-limited (256 KiB, no SVG).

### traefik

give the proxy its **own dedicated host** and do not put the forward-auth `outpost` middleware on it, authentik's
server cannot log in. for example, for an instance with id `invitebot-ak`:

    router rule:  Host(`<avatar host>`) && PathPrefix(`/avatar/`)
    middleware:   addprefix  <plugin_base_path><instance-id>

so `https://<avatar host>/avatar/bob` reaches the plugin at the same path the plugin's other web endpoints use, i.e.
`<your maubot plugin_base_path><instance-id>/avatar/bob`. with maubot's default `plugin_base_path` that means the
prefix is `/_matrix/maubot/plugin/<instance-id>`; if you serve plugins from `/` (as a reverse proxy setup may), it is
just `/<instance-id>`.

### authentik

in the tenant's avatar setting (modes are comma separated, so the url cannot contain commas):

    https://<avatar host>/avatar/%(username)s,gravatar,initials

or, with `avatar_token` set:

    https://<avatar host>/avatar/<avatar_token>/%(username)s,gravatar,initials

things to know about how authentik treats avatar urls:

- it probes the url with a server-side `HEAD` (5 second timeout). a `404`, or any answer whose content type is not
  `image/*`, means "no avatar" and falls through to the next mode. a timeout, a connection or TLS error, or an error
  status that comes with an `image/*` content type marks the **whole hostname** unavailable for 8 hours.
- so make sure the avatar host has a valid certificate before you enable this. a proxy or rate limiter in front of it that
  answers with an html or text error (e.g. 429) will not disable the host, but it does mean "no avatar" for the affected
  users for hours, so don't rate limit the avatar host unless you have to.
- availability is cached for 8 hours per (hostname, md5 of the user's email), not per username. users with an empty
  email, or the same email, share one cached result.
- a "no avatar" result sticks for as long as the user keeps being viewed (viewing refreshes the cache entry). the same
  applies to transient failures, which the plugin reports as 404. after a user sets a matrix avatar it can take a
  while (or a cache clear in authentik) before it shows up.
