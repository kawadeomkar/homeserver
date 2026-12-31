<!-- DOCSIBLE START -->

# 📃 Role overview

## tailscale_policy



Description: Render the tailnet's whole policy, the Proxmox host's entries and then the user's own, for the admin console






<details>
<summary><b>🧩 Argument Specifications in meta/argument_specs</b></summary>

#### Key: main

**Description**: 
- Runs on the controller. Renders the tailnet's policy file as HuJSON, the entries the Proxmox host's remote access needs (its tag, the auto-approver of its routes, the grants that keep tailnet clients to the NAS's web UI, Tailscale's own SSH rule and the tests Tailscale runs on every save), then the user's own entries from tailscale_policy_extra, under a marker naming the setup and what it wrote, and writes it to tailscale_policy_dir as policy.hujson.
- Without the policy client, the owner pastes that file into the admin console. With it, the role writes the policy through Tailscale's API, after reading the live one, refusing one saved elsewhere since unless told, checking the new one with Tailscale and backing the old one up; then it reads it back, and turns on the console's lock when told.
- Writes the file in check mode too, as it changes no machine; reaches the API only to read and check there. Never prints the policy, the secret or a token, and never writes inside the repository.
- The defaults render nothing; the role refuses them.


**Options**:


  - **tailscale_policy_tag**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The tag the Proxmox host joins the tailnet with, tag:<name>.
  
  
  

  - **tailscale_policy_routes**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The LAN's prefixes the host advertises, IPv4 in CIDR form; none, the host joins alone.
  
  
  

  - **tailscale_policy_routes_wider**
    - **Required**: false
    - **Type**: int
    - **Default**: 0
  
    - **Description**: How many bits wider than given the host advertises each route; the auto-approver names that prefix.
  
  
  

  - **tailscale_policy_nas**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The NAS's IPv4 addresses; none, no NAS.
  
  
  

  - **tailscale_policy_proxmox_address**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The Proxmox host's IPv4 address on the LAN, which the marker names the setup by; with routes the tests reach its UI there.
  
  
  

  - **tailscale_policy_macs**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The Macs that back up to the NAS over the tailnet, each {name, address}, its address the Mac's tailnet address.
  
  
  
    
  

  - **tailscale_policy_login**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The owner's Tailscale login, as the admin console's Users page shows it; the src of the tests.
  
  
  

  - **tailscale_policy_extra**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: The user's own entries, by the policy's section names, merged after the project's (README.md).
  
  
  

  - **tailscale_policy_dir**
    - **Required**: false
    - **Type**: str
    - **Default**: ~/.tailscale/homeserver/{{ (tailscale_policy_proxmox_address | trim | hash('sha256'))[:12] }}
  
    - **Description**: This setup's directory, outside any repository, where policy.hujson is written and its backups kept; made 0700, the file 0600. Its setup file names the setup, and a directory another setup's file names is refused.
  
  
  

  - **tailscale_policy_client_id**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The OAuth client's id, scope policy_file; empty, the role only renders the file.
  
  
  

  - **tailscale_policy_client_secret**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The OAuth client's secret; empty, the role only renders the file.
  
  
  

  - **tailscale_policy_overwrite**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: For one run, given with -e, replace a live policy saved elsewhere since the role last wrote it.
  
  
  

  - **tailscale_policy_restore**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: For one run, given with -e, write a backup back, latest (the newest of a write that happened) or one of the backups' file names.
  
  
  

  - **tailscale_policy_api**
    - **Required**: false
    - **Type**: str
    - **Default**: https://api.tailscale.com/api/v2
  
    - **Description**: Tailscale's API, over HTTPS.
  
  
  

  - **tailscale_policy_api_ca**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: A CA file for the API's certificate; empty, the system's.
  
  
  

  - **tailscale_policy_lock**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: Turn on the admin console's lock on the policy once it is written.
  
  
  

  - **tailscale_policy_lock_link**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The page the lock's notice links to; empty, none.
  
  
  

  - **tailscale_policy_write_command**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The command NEXT STEPS names to write a policy a dry run found different.
  
  
  



#### Key: status

**Description**: 
- Runs on the controller, whichever host imports it. With the policy client, asks for a policy_file:read token, reads the live policy and the console's lock, and records in tailscale_policy_status_state whether the tailnet holds what this configuration renders, what the next run would write or refuse, and when this setup last wrote it, from the newest backup's name. Without the client, records that the policy is rendered only.
- Never fails, never prints the policy, the secret or a token; a policy or a token that does not read is recorded as such.


**Options**:


  - **tailscale_policy_tag**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The tag the Proxmox host joins the tailnet with, tag:<name>.
  
  
  

  - **tailscale_policy_routes**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The LAN's prefixes the host advertises, IPv4 in CIDR form; none, the host joins alone.
  
  
  

  - **tailscale_policy_routes_wider**
    - **Required**: false
    - **Type**: int
    - **Default**: 0
  
    - **Description**: How many bits wider than given the host advertises each route; the auto-approver names that prefix.
  
  
  

  - **tailscale_policy_nas**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The NAS's IPv4 addresses; none, no NAS.
  
  
  

  - **tailscale_policy_proxmox_address**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The Proxmox host's IPv4 address on the LAN, which the marker names the setup by; with routes the tests reach its UI there.
  
  
  

  - **tailscale_policy_macs**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The Macs that back up to the NAS over the tailnet, each {name, address}, its address the Mac's tailnet address.
  
  
  
    
  

  - **tailscale_policy_login**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The owner's Tailscale login, as the admin console's Users page shows it; the src of the tests.
  
  
  

  - **tailscale_policy_extra**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: The user's own entries, by the policy's section names, merged after the project's (README.md).
  
  
  

  - **tailscale_policy_dir**
    - **Required**: false
    - **Type**: str
    - **Default**: ~/.tailscale/homeserver/{{ (tailscale_policy_proxmox_address | trim | hash('sha256'))[:12] }}
  
    - **Description**: This setup's directory, outside any repository, where policy.hujson is written and its backups kept; made 0700, the file 0600. Its setup file names the setup, and a directory another setup's file names is refused.
  
  
  

  - **tailscale_policy_client_id**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The OAuth client's id, scope policy_file; empty, the role only renders the file.
  
  
  

  - **tailscale_policy_client_secret**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: The OAuth client's secret; empty, the role only renders the file.
  
  
  

  - **tailscale_policy_api**
    - **Required**: false
    - **Type**: str
    - **Default**: https://api.tailscale.com/api/v2
  
    - **Description**: Tailscale's API, over HTTPS.
  
  
  

  - **tailscale_policy_api_ca**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: A CA file for the API's certificate; empty, the system's.
  
  
  

  - **tailscale_policy_lock**
    - **Required**: false
    - **Type**: bool
    - **Default**: False
  
    - **Description**: Turn on the admin console's lock on the policy once it is written.
  
  
  



</details>




### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [tailscale_policy_tag](defaults/main.yml#L7)   | str |  |    
| [tailscale_policy_routes](defaults/main.yml#L10)   | list | `[]` |    
| [tailscale_policy_routes_wider](defaults/main.yml#L11)   | int | `0` |    
| [tailscale_policy_nas](defaults/main.yml#L13)   | list | `[]` |    
| [tailscale_policy_proxmox_address](defaults/main.yml#L16)   | str |  |    
| [tailscale_policy_macs](defaults/main.yml#L18)   | list | `[]` |    
| [tailscale_policy_login](defaults/main.yml#L20)   | str |  |    
| [tailscale_policy_extra](defaults/main.yml#L23)   | dict | `{}` |    
| [tailscale_policy_dir](defaults/main.yml#L28)   | str | `~/.tailscale/homeserver/{{ (tailscale_policy_proxmox_address ¦ trim ¦ hash('sha256'))[:12] }}` |    
| [tailscale_policy_client_id](defaults/main.yml#L32)   | str |  |    
| [tailscale_policy_client_secret](defaults/main.yml#L33)   | str |  |    
| [tailscale_policy_overwrite](defaults/main.yml#L35)   | bool | `False` |    
| [tailscale_policy_restore](defaults/main.yml#L38)   | str |  |    
| [tailscale_policy_api](defaults/main.yml#L40)   | str | `https://api.tailscale.com/api/v2` |    
| [tailscale_policy_api_ca](defaults/main.yml#L41)   | str |  |    
| [tailscale_policy_lock](defaults/main.yml#L43)   | bool | `False` |    
| [tailscale_policy_lock_link](defaults/main.yml#L44)   | str |  |    
| [tailscale_policy_write_command](defaults/main.yml#L46)   | str |  |    


### Vars

**These are variables with higher priority**
#### File: vars/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [tailscale_policy_inputs](vars/main.yml#L3)   | dict | `{}` |    
| [tailscale_policy_inputs.**tag**](vars/main.yml#L4)   | str | `{{ tailscale_policy_tag }}` |    
| [tailscale_policy_inputs.**routes**](vars/main.yml#L5)   | str | `{{ tailscale_policy_routes }}` |    
| [tailscale_policy_inputs.**wider**](vars/main.yml#L6)   | str | `{{ tailscale_policy_routes_wider }}` |    
| [tailscale_policy_inputs.**nas**](vars/main.yml#L7)   | str | `{{ tailscale_policy_nas }}` |    
| [tailscale_policy_inputs.**proxmox_address**](vars/main.yml#L8)   | str | `{{ tailscale_policy_proxmox_address }}` |    
| [tailscale_policy_inputs.**macs**](vars/main.yml#L9)   | str | `{{ tailscale_policy_macs }}` |    
| [tailscale_policy_inputs.**login**](vars/main.yml#L10)   | str | `{{ tailscale_policy_login }}` |    
| [tailscale_policy_inputs.**extra**](vars/main.yml#L11)   | str | `{{ tailscale_policy_extra }}` |    
| [tailscale_policy_home](vars/main.yml#L13)   | str | `{{ tailscale_policy_dir ¦ string ¦ trim ¦ expanduser ¦ regex_replace('/+$', '') }}` |    
| [tailscale_policy_path](vars/main.yml#L14)   | str | `{{ tailscale_policy_home }}/policy.hujson` |    
| [tailscale_policy_backups](vars/main.yml#L15)   | str | `{{ tailscale_policy_home }}/backups` |    
| [tailscale_policy_claim](vars/main.yml#L18)   | str | `{{ tailscale_policy_home }}/setup` |    
| [tailscale_policy_claimed](vars/main.yml#L19)   | str | `<multiline value: folded_strip>` |    
| [tailscale_policy_claim_error](vars/main.yml#L24)   | str | `<multiline value: folded_strip>` |    
| [tailscale_policy_writes](vars/main.yml#L30)   | str | `<multiline value: folded_strip>` |    


### Tasks


#### File: tasks/api.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| api ¦ Ask Tailscale for a token | ansible.builtin.uri | False |
| api ¦ Check the token | ansible.builtin.assert | False |
| api ¦ Read the tailnet's policy, write it and lock it | block | False |
| api ¦ Read the live policy, as Tailscale keeps it | ansible.builtin.uri | False |
| api ¦ Read the live policy, as JSON | ansible.builtin.uri | False |
| api ¦ Check the reads | ansible.builtin.assert | False |
| api ¦ Find the backups | ansible.builtin.find | True |
| api ¦ Refuse a backup that is not there | ansible.builtin.assert | True |
| api ¦ Read the backup | ansible.builtin.slurp | True |
| api ¦ Work out what to write | ansible.builtin.set_fact | False |
| api ¦ Refuse another setup's policy, before showing any of it | ansible.builtin.assert | False |
| api ¦ Show what the write changes | ansible.builtin.debug | True |
| api ¦ Refuse a policy saved elsewhere since | ansible.builtin.assert | False |
| api ¦ Have Tailscale check the new policy | ansible.builtin.uri | True |
| api ¦ Check Tailscale's answer | ansible.builtin.assert | True |
| api ¦ Write the new policy, the old one backed up first | block | True |
| api ¦ Make the backups' directory | ansible.builtin.file | False |
| api ¦ Back the live policy up | ansible.builtin.copy | False |
| api ¦ Write the policy, if it is still the one read | ansible.builtin.uri | False |
| api ¦ Check the write | ansible.builtin.assert | False |
| api ¦ Read the policy back | ansible.builtin.uri | False |
| api ¦ Count the backup as the write's, which Tailscale accepted | ansible.builtin.command | True |
| api ¦ Check that it reads back as written | ansible.builtin.assert | False |
| api ¦ Read the console's lock | ansible.builtin.uri | True |
| api ¦ Turn the console's lock on | ansible.builtin.uri | True |
| api ¦ Report the policy and the lock | ansible.builtin.debug | False |
| api ¦ Record what is left | ansible.builtin.set_stats | False |

#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Check the role's inputs | ansible.builtin.assert | False | always |
| Make the policy's directory | ansible.builtin.file | False |  |
| Claim the directory for this setup | ansible.builtin.copy | False |  |
| Write the tailnet's policy | ansible.builtin.copy | False |  |
| Say where the policy is, and record it | block | True |  |
| Report where the policy is | ansible.builtin.debug | False |  |
| Record where the policy is | ansible.builtin.set_stats | False |  |
| Write the policy through Tailscale's API | ansible.builtin.import_tasks | True |  |

#### File: tasks/status.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| status ¦ Say the policy is rendered only | ansible.builtin.set_fact | True |
| status ¦ Read the tailnet's policy and its lock | block | True |
| status ¦ Ask Tailscale for a token that only reads | ansible.builtin.uri | False |
| status ¦ Read the live policy, as Tailscale keeps it | ansible.builtin.uri | True |
| status ¦ Read the console's lock | ansible.builtin.uri | True |
| status ¦ Work out what the policy says | ansible.builtin.set_fact | False |


## Task Flow Graphs



### Graph for api.yml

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

  Start-->|Task| api___Ask_Tailscale_for_a_token0[api   ask tailscale for a token]:::task
  api___Ask_Tailscale_for_a_token0-->|Task| api___Check_the_token1[api   check the token]:::task
  api___Check_the_token1-->|Block Start| api___Read_the_tailnet_s_policy__write_it_and_lock_it2_block_start_0[[api   read the tailnet s policy  write it and lock<br>it]]:::block
  api___Read_the_tailnet_s_policy__write_it_and_lock_it2_block_start_0-->|Task| api___Read_the_live_policy__as_Tailscale_keeps_it0[api   read the live policy  as tailscale keeps it]:::task
  api___Read_the_live_policy__as_Tailscale_keeps_it0-->|Task| api___Read_the_live_policy__as_JSON1[api   read the live policy  as json]:::task
  api___Read_the_live_policy__as_JSON1-->|Task| api___Check_the_reads2[api   check the reads]:::task
  api___Check_the_reads2-->|Task| api___Find_the_backups3[api   find the backups<br>When: **tailscale policy restore   length   0**]:::task
  api___Find_the_backups3-->|Task| api___Refuse_a_backup_that_is_not_there4[api   refuse a backup that is not there<br>When: **tailscale policy restore   length   0**]:::task
  api___Refuse_a_backup_that_is_not_there4-->|Task| api___Read_the_backup5[api   read the backup<br>When: **tailscale policy restore   length   0**]:::task
  api___Read_the_backup5-->|Task| api___Work_out_what_to_write6[api   work out what to write]:::task
  api___Work_out_what_to_write6-->|Task| api___Refuse_another_setup_s_policy__before_showing_any_of_it7[api   refuse another setup s policy  before<br>showing any of it]:::task
  api___Refuse_another_setup_s_policy__before_showing_any_of_it7-->|Task| api___Show_what_the_write_changes8[api   show what the write changes<br>When: **tailscale policy plan action     none  and <br>tailscale policy plan changes   length   0**]:::task
  api___Show_what_the_write_changes8-->|Task| api___Refuse_a_policy_saved_elsewhere_since9[api   refuse a policy saved elsewhere since]:::task
  api___Refuse_a_policy_saved_elsewhere_since9-->|Task| api___Have_Tailscale_check_the_new_policy10[api   have tailscale check the new policy<br>When: **tailscale policy plan action     write**]:::task
  api___Have_Tailscale_check_the_new_policy10-->|Task| api___Check_Tailscale_s_answer11[api   check tailscale s answer<br>When: **tailscale policy plan action     write**]:::task
  api___Check_Tailscale_s_answer11-->|Block Start| api___Write_the_new_policy__the_old_one_backed_up_first12_block_start_1[[api   write the new policy  the old one backed up<br>first<br>When: **tailscale policy plan action     write  and not<br>ansible check mode**]]:::block
  api___Write_the_new_policy__the_old_one_backed_up_first12_block_start_1-->|Task| api___Make_the_backups__directory0[api   make the backups  directory]:::task
  api___Make_the_backups__directory0-->|Task| api___Back_the_live_policy_up1[api   back the live policy up]:::task
  api___Back_the_live_policy_up1-->|Task| api___Write_the_policy__if_it_is_still_the_one_read2[api   write the policy  if it is still the one<br>read]:::task
  api___Write_the_policy__if_it_is_still_the_one_read2-->|Task| api___Check_the_write3[api   check the write]:::task
  api___Check_the_write3-->|Task| api___Read_the_policy_back4[api   read the policy back]:::task
  api___Read_the_policy_back4-->|Task| api___Count_the_backup_as_the_write_s__which_Tailscale_accepted5[api   count the backup as the write s  which<br>tailscale accepted<br>When: **tailscale policy back   tailscale policy api<br>error  read     length   0 or  tailscale policy<br>back json   default none      tailscale policy<br>plan data**]:::task
  api___Count_the_backup_as_the_write_s__which_Tailscale_accepted5-->|Task| api___Check_that_it_reads_back_as_written6[api   check that it reads back as written]:::task
  api___Check_that_it_reads_back_as_written6-.->|End of Block| api___Write_the_new_policy__the_old_one_backed_up_first12_block_start_1
  api___Check_that_it_reads_back_as_written6-->|Task| api___Read_the_console_s_lock13[api   read the console s lock<br>When: **tailscale policy lock   bool**]:::task
  api___Read_the_console_s_lock13-->|Task| api___Turn_the_console_s_lock_on14[api   turn the console s lock on<br>When: **tailscale policy lock state     off  and not<br>ansible check mode**]:::task
  api___Turn_the_console_s_lock_on14-->|Task| api___Report_the_policy_and_the_lock15[api   report the policy and the lock]:::task
  api___Report_the_policy_and_the_lock15-->|Task| api___Record_what_is_left16[api   record what is left]:::task
  api___Record_what_is_left16-.->|End of Block| api___Read_the_tailnet_s_policy__write_it_and_lock_it2_block_start_0
  api___Record_what_is_left16-->End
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

  Start-->|Task| Check_the_role_s_inputs0[check the role s inputs]:::task
  Check_the_role_s_inputs0-->|Task| Make_the_policy_s_directory1[make the policy s directory]:::task
  Make_the_policy_s_directory1-->|Task| Claim_the_directory_for_this_setup2[claim the directory for this setup]:::task
  Claim_the_directory_for_this_setup2-->|Task| Write_the_tailnet_s_policy3[write the tailnet s policy]:::task
  Write_the_tailnet_s_policy3-->|Block Start| Say_where_the_policy_is__and_record_it4_block_start_0[[say where the policy is  and record it<br>When: **not tailscale policy writes**]]:::block
  Say_where_the_policy_is__and_record_it4_block_start_0-->|Task| Report_where_the_policy_is0[report where the policy is]:::task
  Report_where_the_policy_is0-->|Task| Record_where_the_policy_is1[record where the policy is]:::task
  Record_where_the_policy_is1-.->|End of Block| Say_where_the_policy_is__and_record_it4_block_start_0
  Record_where_the_policy_is1-->|Import task| Write_the_policy_through_Tailscale_s_API_api_yml_5[/write the policy through tailscale s api<br>When: **tailscale policy writes**<br>import_task: api yml/]:::importTasks
  Write_the_policy_through_Tailscale_s_API_api_yml_5-->End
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

  Start-->|Task| status___Say_the_policy_is_rendered_only0[status   say the policy is rendered only<br>When: **not tailscale policy writes**]:::task
  status___Say_the_policy_is_rendered_only0-->|Block Start| status___Read_the_tailnet_s_policy_and_its_lock1_block_start_0[[status   read the tailnet s policy and its lock<br>When: **tailscale policy writes**]]:::block
  status___Read_the_tailnet_s_policy_and_its_lock1_block_start_0-->|Task| status___Ask_Tailscale_for_a_token_that_only_reads0[status   ask tailscale for a token that only reads]:::task
  status___Ask_Tailscale_for_a_token_that_only_reads0-->|Task| status___Read_the_live_policy__as_Tailscale_keeps_it1[status   read the live policy  as tailscale keeps<br>it<br>When: **tailscale policy token error   length    0**]:::task
  status___Read_the_live_policy__as_Tailscale_keeps_it1-->|Task| status___Read_the_console_s_lock2[status   read the console s lock<br>When: **tailscale policy token error   length    0 and<br>tailscale policy lock   bool**]:::task
  status___Read_the_console_s_lock2-->|Task| status___Work_out_what_the_policy_says3[status   work out what the policy says]:::task
  status___Work_out_what_the_policy_says3-.->|End of Block| status___Read_the_tailnet_s_policy_and_its_lock1_block_start_0
  status___Work_out_what_the_policy_says3-->End
```





## Author Information
homeserver contributors

#### License

none

#### Minimum Ansible Version

2.21

#### Platforms

- **MacOSX**: ['all']
- **GenericLinux**: ['all']


#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
