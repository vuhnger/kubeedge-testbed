# Management access from off campus

`management_source_cidrs` defaults to the two campus ranges, `129.240.0.0/16`
and `193.157.0.0/16`, so an environment applied from campus needs no extra
configuration.

Working from anywhere else means the bastion will refuse the connection, and
`terraform apply` from the new address is what restores it. `terraform.tfvars`
is gitignored, so put the whole list there, campus ranges included, because a
tfvars value replaces the default rather than extending it:

    management_source_cidrs = [
      "129.240.0.0/16",
      "193.157.0.0/16",
      "198.51.100.7/32",
    ]

Read the address to add with `curl -s -4 https://ifconfig.me`. A home address
from an ISP changes, so expect to repeat this; the alternative is the campus
VPN, which puts the workstation back inside the default ranges and needs no
change at all.
