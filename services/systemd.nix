{ config, ... }:
let
  role = config.services.server-role;
in
{
  users.groups.gunicorn.members = [ "nginx" role.user ];
}
