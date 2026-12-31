<!-- DOCSIBLE START -->

# 📃 Role overview

## opnsense



Description: Configure the OPNsense router through its API - its configuration backed up and restored






<details>
<summary><b>🧩 Argument Specifications in meta/argument_specs</b></summary>

#### Key: main

**Description**: 
- Runs on the controller and calls the router's HTTPS API with an API key and secret; nothing goes over SSH.
- It connects, checks the router runs a release it supports, and reports that release and the plugins installed.
- With opnsense_backup_dir, it backs up the router's configuration when it changed, encrypted in OPNsense's own format, and refuses a router that does not descend from the newest backup.
- With opnsense_restore, and only then, it restores a backup through the web UI, onto the router as it is known or onto a fresh install, which reboots into it, then installs the plugins the backup lists that it lacks.
- It proves its API user holds the privileges its stages need, and with opnsense_grant_privileges grants them as root.
- With opnsense_dns_records, it keeps the router's DNS records among Unbound's host overrides; with opnsense_dhcp, the LAN's DHCP on Dnsmasq, taking it over from ISC's DHCP once with opnsense_dhcp_takeover.
- Nothing, neither the key pair nor a password, goes to a server presenting another certificate than the pinned one.


**Options**:


  - **opnsense_api_host**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The router's address.
  
  
  

  - **opnsense_api_port**
    - **Required**: false
    - **Type**: int
    - **Default**: 443
  
    - **Description**: HTTPS port of the router's web server.
  
  
  

  - **opnsense_api_key**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The key of the API key pair. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_api_secret**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The secret of the API key pair. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_validate_certs**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: Verify the router's certificate against the controller's trusted authorities.
  
  
  

  - **opnsense_api_cert_sha256**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: SHA-256 fingerprint of the router's certificate; the key and secret go only to that server. Required while opnsense_validate_certs is off.
  
  
  

  - **opnsense_api_timeout**
    - **Required**: false
    - **Type**: int
    - **Default**: 60
  
    - **Description**: Seconds to wait for the connection and for each answer.
  
  
  

  - **opnsense_min_version**
    - **Required**: false
    - **Type**: str
    - **Default**: 26.7.2
  
    - **Description**: The oldest release the role runs against; an older router fails the run.
  
  
  

  - **opnsense_tested_series**
    - **Required**: false
    - **Type**: list
    - **Default**: ['26.7']
  
    - **Description**: The release series the role was tested on; on another, the DNS records', the DHCP's and the NAT's stages refuse, and the backups still run.
  
  
  

  - **opnsense_backup_dir**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: Where the router's configuration is backed up, outside any repository; empty, nothing is backed up.
  
  
  

  - **opnsense_backup_password**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The password the backups are encrypted with. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_backup_accept**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: Back the router's configuration up even when it does not descend from the newest backup.
  
  
  

  - **opnsense_restore**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: What to restore - latest, or a backup's name; empty, nothing is restored.
  
  
  

  - **opnsense_gui_user**
    - **Required**: false
    - **Type**: str
    - **Default**: root
  
    - **Description**: The web UI user a restore logs in as.
  
  
  

  - **opnsense_gui_password**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: That user's password. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_bootstrap_host**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: Where a fresh install answers; empty, the router's own address.
  
  
  

  - **opnsense_bootstrap_port**
    - **Required**: false
    - **Type**: int
    - **Default**: 443
  
    - **Description**: The HTTPS port a fresh install answers on.
  
  
  

  - **opnsense_bootstrap_cert_sha256**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The SHA-256 of the certificate the fresh install presents, once checked by hand.
  
  
  

  - **opnsense_restore_wait**
    - **Required**: false
    - **Type**: int
    - **Default**: 900
  
    - **Description**: Seconds to wait for the router to come back on its address after a restore, and after the reboot that starts ISC's DHCP once its plugin is installed.
  
  
  

  - **opnsense_restore_poll**
    - **Required**: false
    - **Type**: int
    - **Default**: 15
  
    - **Description**: Seconds between the questions while waiting.
  
  
  

  - **opnsense_service_wait**
    - **Required**: false
    - **Type**: int
    - **Default**: 30
  
    - **Description**: Seconds to wait for a service the role restarts to run again before putting its change back.
  
  
  

  - **opnsense_dns_records**
    - **Required**: False
    - **Type**: list
    - **Default**: none
    - **Description**: 
   - The router's DNS records this role keeps among Unbound's host overrides, marked as its own by opnsense_owner.
   - A hostname of "*" is every name under the domain, the domain included.
   - Unset (null), the role leaves Unbound alone; an empty list deletes its own records.
  
  
  
  
    
  

  - **opnsense_owner**
    - **Required**: false
    - **Type**: str
    - **Default**: homeserver
  
    - **Description**: What marks the router's objects as this role's own, at the start of their description.
  
  
  

  - **opnsense_dhcp**
    - **Required**: False
    - **Type**: dict
    - **Default**: none
    - **Description**: 
   - The LAN's DHCP this role keeps on the router's Dnsmasq, its objects marked as its own by opnsense_owner, and Unbound's forwards of its domain and reverse zone to Dnsmasq.
   - Unset (null), the role leaves the router's DHCP alone, and refuses a router whose Dnsmasq holds its objects.
  
  
  
  
    

    - **interface**
      - **Required**: True
      - **Type**: str
      - **Default**: none
  
      - **Description**: The interface the pool is on, as OPNsense names it (lan).
  
  
  

    - **range_start**
      - **Required**: True
      - **Type**: str
      - **Default**: none
  
      - **Description**: The pool's first address.
  
  
  

    - **range_end**
      - **Required**: True
      - **Type**: str
      - **Default**: none
  
      - **Description**: The pool's last address, in the same /24.
  
  
  

    - **domain**
      - **Required**: True
      - **Type**: str
      - **Default**: none
  
      - **Description**: The domain the machines' names are under.
  
  
  

    - **lease_time**
      - **Required**: True
      - **Type**: int
      - **Default**: none
  
      - **Description**: The pool's leases, in seconds.
  
  
  

    - **host_lease_time**
      - **Required**: True
      - **Type**: int
      - **Default**: none
  
      - **Description**: The leases of a machine with its own entry, in seconds.
  
  
  

    - **hosts**
      - **Required**: True
      - **Type**: list
      - **Default**: none
  
      - **Description**: The machines Dnsmasq knows by their MAC.
  
  
  
    
  


  

  - **opnsense_dhcp_takeover**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
    - **Description**: 
   - For one run, take the LAN's DHCP over from ISC's as opnsense_gui_user, the router backed up first.
  
  
  
  

  - **opnsense_tailscale_direct**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
    - **Description**: 
   - Keep one source NAT rule of the role's own for direct tailnet connections, with Endpoint Independent on.
   - Off, or without opnsense_tailscale_address, the role's rule is turned off when there is one.
  
  
  
  

  - **opnsense_tailscale_address**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The LAN address of the Tailscale node the rule is for; empty, the role keeps no rule.
  
  
  

  - **opnsense_tailscale_port**
    - **Required**: false
    - **Type**: int
    - **Default**: 41641
  
    - **Description**: The UDP port that node's tailscaled listens on, the rule's source port.
  
  
  

  - **opnsense_wan_interface**
    - **Required**: false
    - **Type**: str
    - **Default**: wan
  
    - **Description**: The WAN interface the rule translates on, as OPNsense names it.
  
  
  

  - **opnsense_nat_min_version**
    - **Required**: false
    - **Type**: str
    - **Default**: 26.7.2
  
    - **Description**: The first release whose source NAT has Endpoint Independent; an older router keeps no rule.
  
  
  

  - **opnsense_nat_load_manual_rules**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
    - **Description**: 
   - For one run, set Hybrid from Automatic though the router holds other enabled manual source NAT rules, which Hybrid loads too; without it the run names them and refuses.
  
  
  
  

  - **opnsense_grant_privileges**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
    - **Description**: 
   - For one run, grant the role's API user the privileges its stages need and lacks, as opnsense_gui_user.
  
  
  
  



#### Key: status

**Description**: 
- Runs opnsense_status and records the result in opnsense_status, for roles/status to report. Reads the firmware information, the router's time, memory and disks, Unbound's service and, with opnsense_dhcp, Dnsmasq's service and the leases of its hosts, and the configuration history's revisions against the newest backup in opnsense_backup_dir. Starts no update check.
- Never fails. A router that does not answer, refuses the key or presents another certificate than opnsense_api_cert_sha256 pins leaves opnsense_status without an api_host, with why in its msg, and the key goes to no other server. A read refused for a privilege the key's user lacks leaves its part out and names the privilege, which a run of the main entry point with opnsense_grant_privileges grants.


**Options**:


  - **opnsense_api_host**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The router's address.
  
  
  

  - **opnsense_api_port**
    - **Required**: false
    - **Type**: int
    - **Default**: 443
  
    - **Description**: HTTPS port of the router's web server.
  
  
  

  - **opnsense_api_key**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The key of the API key pair. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_api_secret**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The secret of the API key pair. Keep it in an ansible-vault file.
  
  
  

  - **opnsense_validate_certs**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: Verify the router's certificate against the controller's trusted authorities.
  
  
  

  - **opnsense_api_cert_sha256**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: SHA-256 fingerprint of the router's certificate; the key and secret go only to that server. Required while opnsense_validate_certs is off.
  
  
  

  - **opnsense_api_timeout**
    - **Required**: false
    - **Type**: int
    - **Default**: 60
  
    - **Description**: Seconds to wait for the connection and for each answer; the status read waits 10 at most.
  
  
  

  - **opnsense_dhcp**
    - **Required**: false
    - **Type**: dict
    - **Default**: none
  
    - **Description**: The LAN's DHCP as the main entry point takes it; its hosts' leases are read, by their MACs. Null, Dnsmasq is not read.
  
  
  

  - **opnsense_backup_dir**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: Where the router's configuration is backed up; empty, no backup is compared.
  
  
  



</details>




### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [opnsense_api_host](defaults/main.yml#L7)   | str |  |    
| [opnsense_api_port](defaults/main.yml#L9)   | int | `443` |    
| [opnsense_api_key](defaults/main.yml#L11)   | str |  |    
| [opnsense_api_secret](defaults/main.yml#L12)   | str |  |    
| [opnsense_validate_certs](defaults/main.yml#L13)   | bool | `False` |    
| [opnsense_api_cert_sha256](defaults/main.yml#L17)   | str |  |    
| [opnsense_api_timeout](defaults/main.yml#L19)   | int | `60` |    
| [opnsense_min_version](defaults/main.yml#L22)   | str | `26.7.2` |    
| [opnsense_tested_series](defaults/main.yml#L25)   | list | `[]` |    
| [opnsense_tested_series.**0**](defaults/main.yml#L25)   | str | `26.7` |    
| [opnsense_backup_dir](defaults/main.yml#L30)   | str |  |    
| [opnsense_backup_password](defaults/main.yml#L32)   | str |  |    
| [opnsense_backup_accept](defaults/main.yml#L34)   | bool | `False` |    
| [opnsense_restore](defaults/main.yml#L38)   | str |  |    
| [opnsense_gui_user](defaults/main.yml#L41)   | str | `root` |    
| [opnsense_gui_password](defaults/main.yml#L42)   | str |  |    
| [opnsense_bootstrap_host](defaults/main.yml#L45)   | str |  |    
| [opnsense_bootstrap_port](defaults/main.yml#L46)   | int | `443` |    
| [opnsense_bootstrap_cert_sha256](defaults/main.yml#L49)   | str |  |    
| [opnsense_restore_wait](defaults/main.yml#L52)   | int | `900` |    
| [opnsense_restore_poll](defaults/main.yml#L53)   | int | `15` |    
| [opnsense_service_wait](defaults/main.yml#L56)   | int | `30` |    
| [opnsense_dns_records](defaults/main.yml#L61)   | NoneType | `None` |    
| [opnsense_owner](defaults/main.yml#L64)   | str | `homeserver` |    
| [opnsense_dhcp](defaults/main.yml#L71)   | NoneType | `None` |    
| [opnsense_dhcp_takeover](defaults/main.yml#L74)   | bool | `False` |    
| [opnsense_tailscale_direct](defaults/main.yml#L81)   | bool | `False` |    
| [opnsense_tailscale_address](defaults/main.yml#L83)   | str |  |    
| [opnsense_tailscale_port](defaults/main.yml#L85)   | int | `41641` |    
| [opnsense_wan_interface](defaults/main.yml#L87)   | str | `wan` |    
| [opnsense_nat_min_version](defaults/main.yml#L89)   | str | `26.7.2` |    
| [opnsense_nat_load_manual_rules](defaults/main.yml#L92)   | bool | `False` |    
| [opnsense_grant_privileges](defaults/main.yml#L97)   | bool | `False` |    





### Tasks


#### File: tasks/backup.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| backup ¦ Back up the router's configuration, when it changed | opnsense_backup | False |
| backup ¦ Refuse to back up a router that does not descend from the newest backup | ansible.builtin.assert | False |
| backup ¦ Say what was backed up | ansible.builtin.debug | False |

#### File: tasks/connect.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| connect ¦ Connect to the router and read its release | opnsense_info | False |
| connect ¦ Check the router runs a release the role supports | ansible.builtin.assert | False |
| connect ¦ Report the router's state | ansible.builtin.debug | False |

#### File: tasks/dhcp.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| dhcp ¦ Leave the LAN's DHCP as the restored backup has it | ansible.builtin.debug | True |
| dhcp ¦ Keep the LAN's DHCP | block | True |
| dhcp ¦ Refuse a router whose Dnsmasq holds the role's objects without a DHCP range | opnsense_dhcp | True |
| dhcp ¦ Refuse a release series the role was not tested on | ansible.builtin.assert | True |
| dhcp ¦ Read how ISC's DHCP stands, and refuse what the takeover cannot do | opnsense_dhcp | True |
| dhcp ¦ Back the router up before the takeover, as the fallback | opnsense_backup | True |
| dhcp ¦ Refuse a takeover without a backup to fall back to | ansible.builtin.assert | True |
| dhcp ¦ Keep the LAN's DHCP on the router's Dnsmasq | opnsense_dhcp | True |
| dhcp ¦ Report the LAN's DHCP | ansible.builtin.debug | True |

#### File: tasks/dns.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| dns ¦ Refuse a release series the role was not tested on | ansible.builtin.assert | False |
| dns ¦ Keep the router's DNS records | opnsense_unbound_hosts | False |
| dns ¦ Say what the DNS records are | ansible.builtin.debug | False |

#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Check the role's inputs | ansible.builtin.import_tasks | False | always |
| Configure the router through its API | block | False |  |
| Restore a backup, when asked | ansible.builtin.import_tasks | True |  |
| Connect and report the router's state | ansible.builtin.import_tasks | False |  |
| Prove the privileges this run needs, and grant them when asked | ansible.builtin.import_tasks | False |  |
| Keep the router's DNS records | ansible.builtin.import_tasks | True |  |
| Keep the LAN's DHCP on the router's Dnsmasq | ansible.builtin.import_tasks | False |  |
| Keep the router's rule for direct tailnet connections | ansible.builtin.import_tasks | False |  |
| Back up the router's configuration | ansible.builtin.import_tasks | True |  |

#### File: tasks/nat.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| nat ¦ Keep the rule for direct tailnet connections | block | False |
| nat ¦ Leave the router's NAT as the restored backup has it | ansible.builtin.debug | True |
| nat ¦ Leave a router without Endpoint Independent alone | ansible.builtin.debug | True |
| nat ¦ Refuse a release series the role was not tested on | ansible.builtin.assert | True |
| nat ¦ Read the router's source NAT, and refuse what the stage cannot do | opnsense_source_nat | True |
| nat ¦ Back the router up before changing its NAT, as the undo | opnsense_backup | True |
| nat ¦ Refuse a change without a backup to undo it | ansible.builtin.assert | True |
| nat ¦ Keep the rule, apply it, and drop the states from before it | opnsense_source_nat | True |
| nat ¦ Report the rule for direct tailnet connections | ansible.builtin.debug | True |
| nat ¦ Say why the router's NAT is not read | ansible.builtin.debug | True |

#### File: tasks/privileges.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| privileges ¦ Refuse a grant on a release series the role was not tested on | ansible.builtin.assert | True |
| privileges ¦ Prove the API user holds the privileges this run needs | opnsense_privileges | False |
| privileges ¦ Say what was granted | ansible.builtin.debug | True |
| privileges ¦ Say why a dry run that would grant ends here | ansible.builtin.debug | True |
| privileges ¦ End a dry run that would grant | ansible.builtin.meta | True |

#### File: tasks/restore.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| restore ¦ List the backups | ansible.builtin.find | False |
| restore ¦ Choose the backup to restore, and where a fresh install answers | ansible.builtin.set_fact | False |
| restore ¦ Refuse a backup that is not there | ansible.builtin.assert | False |
| restore ¦ Read the DHCP takeover's record | ansible.builtin.slurp | False |
| restore ¦ Note the backup the DHCP takeover's record names | ansible.builtin.set_fact | False |
| restore ¦ Ask the router at its address whether it is the one known | opnsense_info | False |
| restore ¦ Restore onto the router as it is known | block | True |
| restore ¦ Back the router's configuration up first, as it is | opnsense_backup | False |
| restore ¦ Say the router runs the backup already | ansible.builtin.debug | True |
| restore ¦ Restore the backup onto the router, which then reboots | opnsense_restore | True |
| restore ¦ Restore onto a fresh router | block | True |
| restore ¦ Read the certificate the fresh router presents, sending nothing else | opnsense_restore | True |
| restore ¦ Stop until the fresh router's certificate is pinned | ansible.builtin.assert | False |
| restore ¦ Restore the backup onto the fresh router, which then reboots | opnsense_restore | False |
| restore ¦ Note what was restored | ansible.builtin.set_fact | False |
| restore ¦ Stop for the console when the router's interfaces do not match the backup's | ansible.builtin.assert | False |
| restore ¦ Say what a real run would restore | ansible.builtin.debug | True |
| restore ¦ End a dry run that would restore | ansible.builtin.meta | True |
| restore ¦ Wait for the router to come back on its address | opnsense_info | True |
| restore ¦ Remember that the router runs a restored configuration | ansible.builtin.set_fact | False |
| restore ¦ Install the plugins the restored configuration lists that the router lacks | opnsense_plugins | True |
| restore ¦ Say which plugins were installed | ansible.builtin.debug | True |
| restore ¦ Delete the DHCP takeover's record, whose backup the router now runs | ansible.builtin.file | True |
| restore ¦ Delete an interrupted DHCP run's record of the restarts it left, which the reboot made | ansible.builtin.file | True |
| restore ¦ Delete an interrupted DNS run's record of the restart it left, which the reboot made | ansible.builtin.file | True |
| restore ¦ Delete an interrupted NAT run's record of the change it left unapplied, which the reboot loaded | ansible.builtin.file | True |

#### File: tasks/status.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| status ¦ Read the router's state and health | opnsense_status | False |

#### File: tasks/validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| validate ¦ Check the role's inputs | ansible.builtin.assert | False |


## Task Flow Graphs



### Graph for backup.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| backup___Back_up_the_router_s_configuration__when_it_changed0[backup   back up the router s configuration  when<br>it changed]:::task
  backup___Back_up_the_router_s_configuration__when_it_changed0-->|Task| backup___Refuse_to_back_up_a_router_that_does_not_descend_from_the_newest_backup1[backup   refuse to back up a router that does not<br>descend from the newest backup]:::task
  backup___Refuse_to_back_up_a_router_that_does_not_descend_from_the_newest_backup1-->|Task| backup___Say_what_was_backed_up2[backup   say what was backed up]:::task
  backup___Say_what_was_backed_up2-->End
```


### Graph for connect.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| connect___Connect_to_the_router_and_read_its_release0[connect   connect to the router and read its<br>release]:::task
  connect___Connect_to_the_router_and_read_its_release0-->|Task| connect___Check_the_router_runs_a_release_the_role_supports1[connect   check the router runs a release the role<br>supports]:::task
  connect___Check_the_router_runs_a_release_the_role_supports1-->|Task| connect___Report_the_router_s_state2[connect   report the router s state]:::task
  connect___Report_the_router_s_state2-->End
```


### Graph for dhcp.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| dhcp___Leave_the_LAN_s_DHCP_as_the_restored_backup_has_it0[dhcp   leave the lan s dhcp as the restored backup<br>has it<br>When: **opnsense restored   default false    bool and<br>opnsense dhcp is not none**]:::task
  dhcp___Leave_the_LAN_s_DHCP_as_the_restored_backup_has_it0-->|Block Start| dhcp___Keep_the_LAN_s_DHCP1_block_start_0[[dhcp   keep the lan s dhcp<br>When: **not opnsense restored   default false    bool**]]:::block
  dhcp___Keep_the_LAN_s_DHCP1_block_start_0-->|Task| dhcp___Refuse_a_router_whose_Dnsmasq_holds_the_role_s_objects_without_a_DHCP_range0[dhcp   refuse a router whose dnsmasq holds the<br>role s objects without a dhcp range<br>When: **opnsense dhcp is none**]:::task
  dhcp___Refuse_a_router_whose_Dnsmasq_holds_the_role_s_objects_without_a_DHCP_range0-->|Task| dhcp___Refuse_a_release_series_the_role_was_not_tested_on1[dhcp   refuse a release series the role was not<br>tested on<br>When: **opnsense dhcp is not none**]:::task
  dhcp___Refuse_a_release_series_the_role_was_not_tested_on1-->|Task| dhcp___Read_how_ISC_s_DHCP_stands__and_refuse_what_the_takeover_cannot_do2[dhcp   read how isc s dhcp stands  and refuse what<br>the takeover cannot do<br>When: **opnsense dhcp is not none and opnsense dhcp<br>takeover   bool**]:::task
  dhcp___Read_how_ISC_s_DHCP_stands__and_refuse_what_the_takeover_cannot_do2-->|Task| dhcp___Back_the_router_up_before_the_takeover__as_the_fallback3[dhcp   back the router up before the takeover  as<br>the fallback<br>When: **opnsense dhcp plan takeover   default false  and<br>not opnsense dhcp plan resumed**]:::task
  dhcp___Back_the_router_up_before_the_takeover__as_the_fallback3-->|Task| dhcp___Refuse_a_takeover_without_a_backup_to_fall_back_to4[dhcp   refuse a takeover without a backup to fall<br>back to<br>When: **opnsense dhcp plan takeover   default false  and<br>not opnsense dhcp plan resumed**]:::task
  dhcp___Refuse_a_takeover_without_a_backup_to_fall_back_to4-->|Task| dhcp___Keep_the_LAN_s_DHCP_on_the_router_s_Dnsmasq5[dhcp   keep the lan s dhcp on the router s dnsmasq<br>When: **opnsense dhcp is not none**]:::task
  dhcp___Keep_the_LAN_s_DHCP_on_the_router_s_Dnsmasq5-->|Task| dhcp___Report_the_LAN_s_DHCP6[dhcp   report the lan s dhcp<br>When: **opnsense dhcp is not none**]:::task
  dhcp___Report_the_LAN_s_DHCP6-.->|End of Block| dhcp___Keep_the_LAN_s_DHCP1_block_start_0
  dhcp___Report_the_LAN_s_DHCP6-->End
```


### Graph for dns.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| dns___Refuse_a_release_series_the_role_was_not_tested_on0[dns   refuse a release series the role was not<br>tested on]:::task
  dns___Refuse_a_release_series_the_role_was_not_tested_on0-->|Task| dns___Keep_the_router_s_DNS_records1[dns   keep the router s dns records]:::task
  dns___Keep_the_router_s_DNS_records1-->|Task| dns___Say_what_the_DNS_records_are2[dns   say what the dns records are]:::task
  dns___Say_what_the_DNS_records_are2-->End
```


### Graph for main.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Import task| Check_the_role_s_inputs_validate_yml_0[/check the role s inputs<br>import_task: validate yml/]:::importTasks
  Check_the_role_s_inputs_validate_yml_0-->|Block Start| Configure_the_router_through_its_API1_block_start_0[[configure the router through its api]]:::block
  Configure_the_router_through_its_API1_block_start_0-->|Import task| Restore_a_backup__when_asked_restore_yml_0[/restore a backup  when asked<br>When: **opnsense restore   length   0**<br>import_task: restore yml/]:::importTasks
  Restore_a_backup__when_asked_restore_yml_0-->|Import task| Connect_and_report_the_router_s_state_connect_yml_1[/connect and report the router s state<br>import_task: connect yml/]:::importTasks
  Connect_and_report_the_router_s_state_connect_yml_1-->|Import task| Prove_the_privileges_this_run_needs__and_grant_them_when_asked_privileges_yml_2[/prove the privileges this run needs  and grant<br>them when asked<br>import_task: privileges yml/]:::importTasks
  Prove_the_privileges_this_run_needs__and_grant_them_when_asked_privileges_yml_2-->|Import task| Keep_the_router_s_DNS_records_dns_yml_3[/keep the router s dns records<br>When: **opnsense dns records is not none**<br>import_task: dns yml/]:::importTasks
  Keep_the_router_s_DNS_records_dns_yml_3-->|Import task| Keep_the_LAN_s_DHCP_on_the_router_s_Dnsmasq_dhcp_yml_4[/keep the lan s dhcp on the router s dnsmasq<br>import_task: dhcp yml/]:::importTasks
  Keep_the_LAN_s_DHCP_on_the_router_s_Dnsmasq_dhcp_yml_4-->|Import task| Keep_the_router_s_rule_for_direct_tailnet_connections_nat_yml_5[/keep the router s rule for direct tailnet<br>connections<br>import_task: nat yml/]:::importTasks
  Keep_the_router_s_rule_for_direct_tailnet_connections_nat_yml_5-->|Import task| Back_up_the_router_s_configuration_backup_yml_6[/back up the router s configuration<br>When: **opnsense backup dir   length   0**<br>import_task: backup yml/]:::importTasks
  Back_up_the_router_s_configuration_backup_yml_6-.->|End of Block| Configure_the_router_through_its_API1_block_start_0
  Back_up_the_router_s_configuration_backup_yml_6-->End
```


### Graph for nat.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Block Start| nat___Keep_the_rule_for_direct_tailnet_connections0_block_start_0[[nat   keep the rule for direct tailnet connections]]:::block
  nat___Keep_the_rule_for_direct_tailnet_connections0_block_start_0-->|Task| nat___Leave_the_router_s_NAT_as_the_restored_backup_has_it0[nat   leave the router s nat as the restored<br>backup has it<br>When: **restored**]:::task
  nat___Leave_the_router_s_NAT_as_the_restored_backup_has_it0-->|Task| nat___Leave_a_router_without_Endpoint_Independent_alone1[nat   leave a router without endpoint independent<br>alone<br>When: **not  restored and not  release**]:::task
  nat___Leave_a_router_without_Endpoint_Independent_alone1-->|Task| nat___Refuse_a_release_series_the_role_was_not_tested_on2[nat   refuse a release series the role was not<br>tested on<br>When: **not  restored and  release and  on**]:::task
  nat___Refuse_a_release_series_the_role_was_not_tested_on2-->|Task| nat___Read_the_router_s_source_NAT__and_refuse_what_the_stage_cannot_do3[nat   read the router s source nat  and refuse<br>what the stage cannot do<br>When: **not  restored and  release and  tested**]:::task
  nat___Read_the_router_s_source_NAT__and_refuse_what_the_stage_cannot_do3-->|Task| nat___Back_the_router_up_before_changing_its_NAT__as_the_undo4[nat   back the router up before changing its nat <br>as the undo<br>When: **opnsense nat plan writes   default false  or<br>opnsense nat plan unapplied   default false   and<br>opnsense backup dir   length   0 and not opnsense<br>nat plan fallback   default**]:::task
  nat___Back_the_router_up_before_changing_its_NAT__as_the_undo4-->|Task| nat___Refuse_a_change_without_a_backup_to_undo_it5[nat   refuse a change without a backup to undo it<br>When: **opnsense nat backup state is defined**]:::task
  nat___Refuse_a_change_without_a_backup_to_undo_it5-->|Task| nat___Keep_the_rule__apply_it__and_drop_the_states_from_before_it6[nat   keep the rule  apply it  and drop the states<br>from before it<br>When: **opnsense nat plan changed   default false  and not<br>ansible check mode**]:::task
  nat___Keep_the_rule__apply_it__and_drop_the_states_from_before_it6-->|Task| nat___Report_the_rule_for_direct_tailnet_connections7[nat   report the rule for direct tailnet<br>connections<br>When: **opnsense nat plan is not skipped**]:::task
  nat___Report_the_rule_for_direct_tailnet_connections7-->|Task| nat___Say_why_the_router_s_NAT_is_not_read8[nat   say why the router s nat is not read<br>When: **not  restored and  release and not  tested and not<br> on**]:::task
  nat___Say_why_the_router_s_NAT_is_not_read8-.->|End of Block| nat___Keep_the_rule_for_direct_tailnet_connections0_block_start_0
  nat___Say_why_the_router_s_NAT_is_not_read8-->End
```


### Graph for privileges.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| privileges___Refuse_a_grant_on_a_release_series_the_role_was_not_tested_on0[privileges   refuse a grant on a release series<br>the role was not tested on<br>When: **opnsense grant privileges   bool**]:::task
  privileges___Refuse_a_grant_on_a_release_series_the_role_was_not_tested_on0-->|Task| privileges___Prove_the_API_user_holds_the_privileges_this_run_needs1[privileges   prove the api user holds the<br>privileges this run needs]:::task
  privileges___Prove_the_API_user_holds_the_privileges_this_run_needs1-->|Task| privileges___Say_what_was_granted2[privileges   say what was granted<br>When: **opnsense privileges state granted   length   0**]:::task
  privileges___Say_what_was_granted2-->|Task| privileges___Say_why_a_dry_run_that_would_grant_ends_here3[privileges   say why a dry run that would grant<br>ends here<br>When: **ansible check mode and opnsense privileges state<br>granted   length   0**]:::task
  privileges___Say_why_a_dry_run_that_would_grant_ends_here3-->|Task| privileges___End_a_dry_run_that_would_grant4[privileges   end a dry run that would grant<br>When: **ansible check mode and opnsense privileges state<br>granted   length   0**]:::task
  privileges___End_a_dry_run_that_would_grant4-->End
```


### Graph for restore.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| restore___List_the_backups0[restore   list the backups]:::task
  restore___List_the_backups0-->|Task| restore___Choose_the_backup_to_restore__and_where_a_fresh_install_answers1[restore   choose the backup to restore  and where<br>a fresh install answers]:::task
  restore___Choose_the_backup_to_restore__and_where_a_fresh_install_answers1-->|Task| restore___Refuse_a_backup_that_is_not_there2[restore   refuse a backup that is not there]:::task
  restore___Refuse_a_backup_that_is_not_there2-->|Task| restore___Read_the_DHCP_takeover_s_record3[restore   read the dhcp takeover s record]:::task
  restore___Read_the_DHCP_takeover_s_record3-->|Task| restore___Note_the_backup_the_DHCP_takeover_s_record_names4[restore   note the backup the dhcp takeover s<br>record names]:::task
  restore___Note_the_backup_the_DHCP_takeover_s_record_names4-->|Task| restore___Ask_the_router_at_its_address_whether_it_is_the_one_known5[restore   ask the router at its address whether it<br>is the one known]:::task
  restore___Ask_the_router_at_its_address_whether_it_is_the_one_known5-->|Block Start| restore___Restore_onto_the_router_as_it_is_known6_block_start_0[[restore   restore onto the router as it is known<br>When: **opnsense known version is defined**]]:::block
  restore___Restore_onto_the_router_as_it_is_known6_block_start_0-->|Task| restore___Back_the_router_s_configuration_up_first__as_it_is0[restore   back the router s configuration up first<br> as it is]:::task
  restore___Back_the_router_s_configuration_up_first__as_it_is0-->|Task| restore___Say_the_router_runs_the_backup_already1[restore   say the router runs the backup already<br>When: **opnsense before router id    opnsense restore<br>file   basename**]:::task
  restore___Say_the_router_runs_the_backup_already1-->|Task| restore___Restore_the_backup_onto_the_router__which_then_reboots2[restore   restore the backup onto the router <br>which then reboots<br>When: **opnsense before router id    opnsense restore<br>file   basename**]:::task
  restore___Restore_the_backup_onto_the_router__which_then_reboots2-.->|End of Block| restore___Restore_onto_the_router_as_it_is_known6_block_start_0
  restore___Restore_the_backup_onto_the_router__which_then_reboots2-->|Block Start| restore___Restore_onto_a_fresh_router7_block_start_0[[restore   restore onto a fresh router<br>When: **opnsense known version is not defined**]]:::block
  restore___Restore_onto_a_fresh_router7_block_start_0-->|Task| restore___Read_the_certificate_the_fresh_router_presents__sending_nothing_else0[restore   read the certificate the fresh router<br>presents  sending nothing else<br>When: **not opnsense bootstrap cert sha256**]:::task
  restore___Read_the_certificate_the_fresh_router_presents__sending_nothing_else0-->|Task| restore___Stop_until_the_fresh_router_s_certificate_is_pinned1[restore   stop until the fresh router s<br>certificate is pinned]:::task
  restore___Stop_until_the_fresh_router_s_certificate_is_pinned1-->|Task| restore___Restore_the_backup_onto_the_fresh_router__which_then_reboots2[restore   restore the backup onto the fresh router<br> which then reboots]:::task
  restore___Restore_the_backup_onto_the_fresh_router__which_then_reboots2-.->|End of Block| restore___Restore_onto_a_fresh_router7_block_start_0
  restore___Restore_the_backup_onto_the_fresh_router__which_then_reboots2-->|Task| restore___Note_what_was_restored8[restore   note what was restored]:::task
  restore___Note_what_was_restored8-->|Task| restore___Stop_for_the_console_when_the_router_s_interfaces_do_not_match_the_backup_s9[restore   stop for the console when the router s<br>interfaces do not match the backup s]:::task
  restore___Stop_for_the_console_when_the_router_s_interfaces_do_not_match_the_backup_s9-->|Task| restore___Say_what_a_real_run_would_restore10[restore   say what a real run would restore<br>When: **opnsense restore result would restore   default<br>false**]:::task
  restore___Say_what_a_real_run_would_restore10-->|Task| restore___End_a_dry_run_that_would_restore11[restore   end a dry run that would restore<br>When: **opnsense restore result would restore   default<br>false**]:::task
  restore___End_a_dry_run_that_would_restore11-->|Task| restore___Wait_for_the_router_to_come_back_on_its_address12[restore   wait for the router to come back on its<br>address<br>When: **opnsense restore result restored   default false**]:::task
  restore___Wait_for_the_router_to_come_back_on_its_address12-->|Task| restore___Remember_that_the_router_runs_a_restored_configuration13[restore   remember that the router runs a restored<br>configuration]:::task
  restore___Remember_that_the_router_runs_a_restored_configuration13-->|Task| restore___Install_the_plugins_the_restored_configuration_lists_that_the_router_lacks14[restore   install the plugins the restored<br>configuration lists that the router lacks<br>When: **opnsense restored   bool**]:::task
  restore___Install_the_plugins_the_restored_configuration_lists_that_the_router_lacks14-->|Task| restore___Say_which_plugins_were_installed15[restore   say which plugins were installed<br>When: **opnsense restored   bool and  opnsense plugins<br>changed**]:::task
  restore___Say_which_plugins_were_installed15-->|Task| restore___Delete_the_DHCP_takeover_s_record__whose_backup_the_router_now_runs16[restore   delete the dhcp takeover s record  whose<br>backup the router now runs<br>When: **opnsense takeover backup    opnsense restore file<br>  basename**]:::task
  restore___Delete_the_DHCP_takeover_s_record__whose_backup_the_router_now_runs16-->|Task| restore___Delete_an_interrupted_DHCP_run_s_record_of_the_restarts_it_left__which_the_reboot_made17[restore   delete an interrupted dhcp run s record<br>of the restarts it left  which the reboot made<br>When: **opnsense restored   bool**]:::task
  restore___Delete_an_interrupted_DHCP_run_s_record_of_the_restarts_it_left__which_the_reboot_made17-->|Task| restore___Delete_an_interrupted_DNS_run_s_record_of_the_restart_it_left__which_the_reboot_made18[restore   delete an interrupted dns run s record<br>of the restart it left  which the reboot made<br>When: **opnsense restored   bool**]:::task
  restore___Delete_an_interrupted_DNS_run_s_record_of_the_restart_it_left__which_the_reboot_made18-->|Task| restore___Delete_an_interrupted_NAT_run_s_record_of_the_change_it_left_unapplied__which_the_reboot_loaded19[restore   delete an interrupted nat run s record<br>of the change it left unapplied  which the reboot<br>loaded<br>When: **opnsense restored   bool**]:::task
  restore___Delete_an_interrupted_NAT_run_s_record_of_the_change_it_left_unapplied__which_the_reboot_loaded19-->End
```


### Graph for status.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| status___Read_the_router_s_state_and_health0[status   read the router s state and health]:::task
  status___Read_the_router_s_state_and_health0-->End
```


### Graph for validate.yml

```mermaid
flowchart TD
Start
classDef block stroke:#3498db,stroke-width:2px;
classDef task stroke:#4b76bb,stroke-width:2px;
classDef includeTasks stroke:#16a085,stroke-width:2px;
classDef importTasks stroke:#34495e,stroke-width:2px;
classDef includeRole stroke:#2980b9,stroke-width:2px;
classDef importRole stroke:#699ba7,stroke-width:2px;
classDef includeVars stroke:#8e44ad,stroke-width:2px;
classDef rescue stroke:#665352,stroke-width:2px;

  Start-->|Task| validate___Check_the_role_s_inputs0[validate   check the role s inputs]:::task
  validate___Check_the_role_s_inputs0-->End
```





## Author Information
homeserver contributors

#### License

none

#### Minimum Ansible Version

2.21

#### Platforms

- **GenericLinux**: ['all']


#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
