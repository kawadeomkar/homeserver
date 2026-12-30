<!-- DOCSIBLE START -->

# 📃 Role overview

## tailscale_policy



Description: Render the tailnet's whole policy, the Proxmox host's entries and then the user's own, for the admin console






<details>
<summary><b>🧩 Argument Specifications in meta/argument_specs</b></summary>

#### Key: main

**Description**: 
- Runs on the controller. Renders the tailnet's policy file as HuJSON, the entries the Proxmox host's remote access needs (its tag, the auto-approver of its routes, the grants that keep tailnet clients to the NAS's web UI, Tailscale's own SSH rule and the tests Tailscale runs on every save), then the user's own entries from tailscale_policy_extra, and writes it to tailscale_policy_dir as policy.hujson, for the owner to paste into the admin console.
- Changes no machine, so it writes the file in check mode too. Never prints the policy, which holds the LAN's addresses and the owner's login, and never writes it inside the repository.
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
  
    - **Description**: The Proxmox host's IPv4 address on the LAN, where the tests reach its UI when there are routes.
  
  
  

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
    - **Default**: ~/.tailscale/homeserver
  
    - **Description**: Where policy.hujson is written, outside any repository; made 0700, the file 0600.
  
  
  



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
| [tailscale_policy_proxmox_address](defaults/main.yml#L15)   | str |  |    
| [tailscale_policy_macs](defaults/main.yml#L17)   | list | `[]` |    
| [tailscale_policy_login](defaults/main.yml#L19)   | str |  |    
| [tailscale_policy_extra](defaults/main.yml#L22)   | dict | `{}` |    
| [tailscale_policy_dir](defaults/main.yml#L25)   | str | `~/.tailscale/homeserver` |    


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
| [tailscale_policy_path](vars/main.yml#L13)   | str | `{{ tailscale_policy_dir ¦ string ¦ trim ¦ expanduser ¦ regex_replace('/+$', '') }}/policy.hujson` |    


### Tasks


#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Check the role's inputs | ansible.builtin.assert | False | always |
| Make the policy's directory | ansible.builtin.file | False |  |
| Write the tailnet's policy | ansible.builtin.copy | False |  |
| Say where the policy is, and record it | block | False |  |
| Report where the policy is | ansible.builtin.debug | False |  |
| Record where the policy is | ansible.builtin.set_stats | False |  |


## Task Flow Graphs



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
  Make_the_policy_s_directory1-->|Task| Write_the_tailnet_s_policy2[write the tailnet s policy]:::task
  Write_the_tailnet_s_policy2-->|Block Start| Say_where_the_policy_is__and_record_it3_block_start_0[[say where the policy is  and record it]]:::block
  Say_where_the_policy_is__and_record_it3_block_start_0-->|Task| Report_where_the_policy_is0[report where the policy is]:::task
  Report_where_the_policy_is0-->|Task| Record_where_the_policy_is1[record where the policy is]:::task
  Record_where_the_policy_is1-.->|End of Block| Say_where_the_policy_is__and_record_it3_block_start_0
  Record_where_the_policy_is1-->End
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
