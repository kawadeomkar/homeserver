<!-- DOCSIBLE START -->

# 📃 Role overview

## contracts



Description: Compare the shapes of the machines' answers with their fakes'






<details>
<summary><b>🧩 Argument Specifications in meta/argument_specs</b></summary>

#### Key: main

**Description**: 
- Makes the fixed list of reads of the system contracts_system names (module_utils/contract_reads.py), each one a role's code makes too, and compares each answer's shape, its key paths and types, with its fake's.
- Only reads, and leaves what it found, never a value, in the fact contracts_result.
- A machine that does not answer is recorded, not a failure.
- The defaults do nothing.


**Options**:


  - **contracts_system**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: What this host is read as; empty reads nothing.
  
      - **Choices**:
    
          - 
    
          - nas
    
          - proxmox
    
          - router
    
          - tailnet
    
          - cluster
    
  
  
  

  - **contracts_only**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The systems this run compares; empty means every one.
  
      - **Choices**:
    
          - nas
    
          - proxmox
    
          - router
    
          - tailnet
    
          - cluster
    
  
  
  

  - **contracts_fakes**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: The shapes of the fakes' answers, by system and read, as tests/integration/contract_fakes.py prints them.
  
  
  

  - **contracts_connection**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: How contract_read reaches the system, by its options' names, the credentials among them.
  
  
  

  - **contracts_timeout**
    - **Required**: false
    - **Type**: int
    - **Default**: 30
  
    - **Description**: Seconds each read may take.
  
  
  

  - **contracts_found**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: What the report entry point prints, each system's reads as contract_read returns them.
  
  
  

  - **contracts_next_command**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: What NEXT STEPS adds under a machine that differs from its fake.
  
  
  



#### Key: report

**Description**: 
- Prints each difference, records what is left to do for NEXT STEPS, and fails when an answer differs or a read had none.


**Options**:


  - **contracts_system**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: What this host is read as; empty reads nothing.
  
      - **Choices**:
    
          - 
    
          - nas
    
          - proxmox
    
          - router
    
          - tailnet
    
          - cluster
    
  
  
  

  - **contracts_only**
    - **Required**: false
    - **Type**: list
    - **Default**: []
  
    - **Description**: The systems this run compares; empty means every one.
  
      - **Choices**:
    
          - nas
    
          - proxmox
    
          - router
    
          - tailnet
    
          - cluster
    
  
  
  

  - **contracts_fakes**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: The shapes of the fakes' answers, by system and read, as tests/integration/contract_fakes.py prints them.
  
  
  

  - **contracts_connection**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: How contract_read reaches the system, by its options' names, the credentials among them.
  
  
  

  - **contracts_timeout**
    - **Required**: false
    - **Type**: int
    - **Default**: 30
  
    - **Description**: Seconds each read may take.
  
  
  

  - **contracts_found**
    - **Required**: false
    - **Type**: dict
    - **Default**: {}
  
    - **Description**: What the report entry point prints, each system's reads as contract_read returns them.
  
  
  

  - **contracts_next_command**
    - **Required**: false
    - **Type**: str
    - **Default**: 
  
    - **Description**: What NEXT STEPS adds under a machine that differs from its fake.
  
  
  



</details>




### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [contracts_system](defaults/main.yml#L6)   | str |  |    
| [contracts_only](defaults/main.yml#L8)   | list | `[]` |    
| [contracts_fakes](defaults/main.yml#L10)   | dict | `{}` |    
| [contracts_connection](defaults/main.yml#L13)   | dict | `{}` |    
| [contracts_timeout](defaults/main.yml#L15)   | int | `30` |    
| [contracts_found](defaults/main.yml#L17)   | dict | `{}` |    
| [contracts_next_command](defaults/main.yml#L19)   | str |  |    





### Tasks


#### File: tasks/main.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Compare the machine's answers with its fake's | block | True |
| Refuse a system whose fake was not read | ansible.builtin.assert | False |
| Make the reads and compare their shapes | contract_read | False |
| Keep what was found | ansible.builtin.set_fact | False |

#### File: tasks/report.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| report ¦ Say how the answers differ | ansible.builtin.debug | False |
| report ¦ Record what differs | ansible.builtin.set_stats | False |
| report ¦ Fail when no machine was read | ansible.builtin.assert | False |
| report ¦ Fail when an answer differs or is missing | ansible.builtin.assert | False |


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

  Start-->|Block Start| Compare_the_machine_s_answers_with_its_fake_s0_block_start_0[[compare the machine s answers with its fake s<br>When: **contracts system   length   0 and  contracts only <br> length    0 or contracts system in contracts only<br>**]]:::block
  Compare_the_machine_s_answers_with_its_fake_s0_block_start_0-->|Task| Refuse_a_system_whose_fake_was_not_read0[refuse a system whose fake was not read]:::task
  Refuse_a_system_whose_fake_was_not_read0-->|Task| Make_the_reads_and_compare_their_shapes1[make the reads and compare their shapes]:::task
  Make_the_reads_and_compare_their_shapes1-->|Task| Keep_what_was_found2[keep what was found]:::task
  Keep_what_was_found2-.->|End of Block| Compare_the_machine_s_answers_with_its_fake_s0_block_start_0
  Keep_what_was_found2-->End
```


### Graph for report.yml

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

  Start-->|Task| report___Say_how_the_answers_differ0[report   say how the answers differ]:::task
  report___Say_how_the_answers_differ0-->|Task| report___Record_what_differs1[report   record what differs]:::task
  report___Record_what_differs1-->|Task| report___Fail_when_no_machine_was_read2[report   fail when no machine was read]:::task
  report___Fail_when_no_machine_was_read2-->|Task| report___Fail_when_an_answer_differs_or_is_missing3[report   fail when an answer differs or is missing]:::task
  report___Fail_when_an_answer_differs_or_is_missing3-->End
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
