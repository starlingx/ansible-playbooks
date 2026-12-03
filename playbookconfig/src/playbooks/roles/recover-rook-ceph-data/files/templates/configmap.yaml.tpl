---
apiVersion: v1
kind: ConfigMap
metadata:
  name: rook-ceph-recovery
  namespace: rook-ceph
data:
  provision.sh: |-
    #!/bin/bash
    set -x

    if [ "${MON_HOST}"x == ""x ]; then
      MON_HOST=$(echo ${ROOK_MONS} | sed 's/[a-z]\+=//g')
    fi

    cat > /etc/ceph/ceph.conf << EOF
    [global]
    mon_host = ${MON_HOST}
    EOF

    admin_keyring=$(echo ${ADMIN_KEYRING} | cut -f4 -d' ')
    cat >  /etc/ceph/ceph.client.admin.keyring << EOF
    [client.admin]
    key = $admin_keyring
    EOF

  common.sh: |-
    #!/bin/bash
    set -x

    TIME_AFTER_SCALE=$([ "${RECOVERY_TYPE}" == "SINGLE_HOST" ] && echo "1s" || echo "10s")
    TIME_WAIT_DELETE=$([ "${RECOVERY_TYPE}" == "SINGLE_HOST" ] && echo "1s" || echo "30s")
    TIME_WAIT_READY=$([ "${RECOVERY_TYPE}" == "SINGLE_HOST" ] && echo "1s" || echo "60s")
    TIME_RETRY=$([ "${RECOVERY_TYPE}" == "SINGLE_HOST" ] && echo "2s" || echo "5s")
    TIME_WAIT_JOB_COMPLETE="120s"
    TIME_WAIT_FOR_STATUS="30s"

    # Checks the k8s API for 15 minutes. After the timeout, rook-ceph recovery will fail.
    # Uses a real API request to confirm the API server can process operations,
    # not just respond to lightweight health probes.
    # Returns 0 if healthy on first try, 1 if it had to wait for recovery.
    check_k8s_health(){
      local cmd_output rc
      for i in {1..180}
      do
        cmd_output=$(kubectl get pods -n rook-ceph 2>&1)
        rc=$?
        if [ $rc -eq 0 ]; then
          # Return 1 if we had to wait (i > 1), 0 if healthy immediately
          [ $i -gt 1 ] && return 1
          return 0
        fi
        sleep 5
      done
      fail "Kubernetes health check failed (rc=${rc}): ${cmd_output}"
    }

    exec_k8s_cmd() {
      local cmd_output rc
      echo "[$(date '+%Y-%m-%d %H:%M:%S')] exec_k8s_cmd: $@" >&2
      # Check if a callback variable is provided
      if [[ -v $1 ]] || ! command -v "$1" &>/dev/null; then
        local -n cmd_output=$1
        shift
      fi

      # Try running the command up to 3 times. If a failure is due to API server
      # unavailability (detected by check_k8s_health needing to wait), reset the
      # retry counter since the failure was not caused by the command itself.
      local retries=0
      while [ $retries -lt 3 ]; do
        cmd_output=$("$@" 2>&1)
        rc=$?
        echo "$cmd_output"
        if [ "$rc" -eq 0 ]; then
          return 0
        # If it is a 'kubectl wait' command, the expected behavior is that the command fails,
        # so there is specific handling for that case.
        elif [[ "$@" =~ "wait" ]]; then
          if [[ "$cmd_output" =~ "no matching resources" ]]; then
              return 0
          elif [[ "$cmd_output" =~ "timed out waiting"|"condition not met" ]]; then
              return 1
          fi
        elif [[ "$cmd_output" =~ "no objects passed" ]]; then
          return 0
        fi
        if ! check_k8s_health; then
          # API server was unavailable, reset retries
          retries=0
        else
          retries=$((retries + 1))
        fi
      done
      fail "command '$@' failed (rc=${rc}): ${cmd_output}"
    }

    exec_ceph_cmd() {
      local cmd_output rc
      local timeout=60
      echo "[$(date '+%Y-%m-%d %H:%M:%S')] exec_ceph_cmd: $@" >&2
      # Check if a callback variable is provided
      if [[ -v $1 ]] || ! command -v "$1" &>/dev/null; then
        local -n cmd_output=$1
        shift
      fi

      # Check if the command contains "config", "tool" or "scan" to adjust the timeout
      if [[ "$@" =~ "config" ]]; then
        timeout=30   # Timeout for commands related to "config"
      elif [[ "$@" =~ "journal" ]]; then
        timeout=600  # Timeout for commands related to "journal"
      elif [[ "$@" =~ "tool" ]]; then
        timeout=180  # Timeout for commands related to "tool"
      elif [[ "$@" =~ "scan" ]]; then
        timeout=600  # Timeout for commands related to "scan"
      fi

      # Timeout set by the caller
      if [ -n "${CEPH_CMD_TIMEOUT}" ]; then
        timeout=${CEPH_CMD_TIMEOUT}
      fi

      # Try running the command 3 times
      for i in {1..3}; do
        cmd_output=$(timeout "$timeout" "$@" 2>&1)
        rc=$?
        echo "$cmd_output"
        if [ "$rc" -eq 0 ]; then
          return 0
        fi
        sleep 10
      done

      # Do not fail recovery if it is config or scan command.
      if [[ "$@" =~ (config|scan) ]]; then
        return $rc
      fi

      # Do not fail recovery if the command is optional
      if [ "${CEPH_CMD_OPTIONAL}" == true ]; then
        return $rc
      fi
      fail "command '$@' failed (rc=${rc}): ${cmd_output}"
    }

    # If replicas=1: wait for pods with the given label to become ready.
    # If replicas=0: wait for pods to be deleted; if they are not deleted within the timeout, force their deletion.
    # If wait_label is not provided, it defaults to the label argument.
    kubectl_scale_deployment() {
      local label="$1"
      local wait_label=$([ "$#" -eq 3 ] && echo "$2" || echo "$label")
      local replicas="${!#}"
      exec_k8s_cmd kubectl -n rook-ceph scale deployment -l "${label}" --replicas="${replicas}"
      if [ "$replicas" -eq 0 ]; then
        if [ -n "$wait_label" ]; then
          exec_k8s_cmd kubectl -n rook-ceph wait --for=delete pod -l "${wait_label}" --timeout=${TIME_WAIT_DELETE}
        fi
        exec_k8s_cmd kubectl -n rook-ceph delete pod -l "${label}" --grace-period=0 --force
      elif [ "$replicas" -eq 1 ] && [ -n "$wait_label" ]; then
        sleep "${TIME_AFTER_SCALE}"
        exec_k8s_cmd kubectl -n rook-ceph wait --for=condition=Ready pod -l "${wait_label}" --timeout=${TIME_WAIT_READY}
      fi
    }

    # Checks if the current recovery status is any of the desired statuses
    check_status() {
      local desired_status="$1"
      local status=""
      exec_k8s_cmd status kubectl -n rook-ceph get configmap rook-ceph-recovery -o jsonpath='{.data.status}'
      for s in $desired_status; do
        if [[ "$status" == "$s" ]]; then
          return 0
        fi
      done
      return 1
    }

    # Wait until the job with the given label is completed. This function is blocking
    # because it needs to complete to advance the recovery to the next step.
    wait_job_complete(){
      local label=$1
      # The job must exist before waiting, so a missing job is not mistaken for completion.
      local job_count
      exec_k8s_cmd job_count kubectl -n rook-ceph get job -l "${label}" --no-headers --ignore-not-found -o name
      if [ -z "${job_count}" ]; then
        fail "Expected job '${label}' was not found; recovery step cannot be skipped."
      fi
      while true
      do
        if exec_k8s_cmd kubectl -n rook-ceph wait --for=condition=complete job -l "${label}" --timeout=${TIME_WAIT_JOB_COMPLETE}; then
          break
        fi
        check_failure
      done
    }

    # It is used inside worker pods to check if the current status is
    # as expected so that execution can be started.
    wait_for_status() {
      local desired_status="$1"
      while true
      do
        # TODO: Instead of sleep, use 'kubectl wait'
        if check_status "$desired_status"; then
          break
        elif [[ ! "$desired_status" =~ "recovery-failed" ]]; then
          check_failure
        fi
        sleep "${TIME_WAIT_FOR_STATUS}"
      done
    }

    # The monstore rebuild loses the FSMap, so the new mds may reuse an old
    # incarnation and its writes be dropped by the OSDs as duplicates.

    # Updates MAX_MDS_INC from the PG log of a stopped OSD (optional)
    update_max_mds_incarnation() {
      local osd_dir="$1"
      local osdmap=/tmp/osdmap
      local osdmap_dump pools pgs pg reqids inc
      # "--no-mon-config" would get the 30s timeout of "config"
      local CEPH_CMD_OPTIONAL=true CEPH_CMD_TIMEOUT=180

      if ! exec_ceph_cmd ceph-objectstore-tool --data-path ${osd_dir} --no-mon-config --op get-osdmap --file ${osdmap}; then
        echo "WARNING: unable to get the osdmap of ${osd_dir}. Skipping mds incarnation check."
        return 0
      fi
      if ! exec_ceph_cmd osdmap_dump osdmaptool ${osdmap} --print; then
        echo "WARNING: unable to read the osdmap of ${osd_dir}. Skipping mds incarnation check."
        rm -f ${osdmap}
        return 0
      fi

      # CephFS pools of every tier: kube-cephfs[-<tier>]-{metadata,data}
      pools=$(echo "${osdmap_dump}" | awk "/^pool [0-9]+ 'kube-cephfs(-[^']+)?-(metadata|data)'/ {print \$2}")
      rm -f ${osdmap}

      if ! exec_ceph_cmd pgs ceph-objectstore-tool --data-path ${osd_dir} --no-mon-config --op list-pgs; then
        echo "WARNING: unable to list the PGs of ${osd_dir}. Skipping mds incarnation check."
        return 0
      fi

      for pg in ${pgs}; do
        if ! echo "${pools}" | grep -qx "${pg%%.*}"; then
          continue
        fi

        if ! exec_ceph_cmd reqids bash -c "set -o pipefail; \
            ceph-objectstore-tool --data-path ${osd_dir} --no-mon-config --pgid ${pg} --op log \
            | { grep -o 'mds\.[0-9]\+\.[0-9]\+:' || true; } | sort -u"; then
          echo "WARNING: unable to get the PG log of ${pg} (${osd_dir}). Skipping mds incarnation check."
          return 0
        fi

        for inc in $(echo "${reqids}" | cut -d. -f3 | tr -d ':'); do
          if [[ "${inc}" =~ ^[0-9]+$ ]] && [ "${inc}" -gt "${MAX_MDS_INC}" ]; then
            MAX_MDS_INC=${inc}
          fi
        done
      done
    }

    # Saves MAX_MDS_INC of this host in the recovery configmap
    save_max_mds_incarnation() {
      local patch=$(printf '{"data": {"mds_max_incarnation_%s": "%s"}}' "${HOSTNAME}" "$1")
      exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery --type=merge -p "$patch"
    }

    # Update the "status" of the rook-ceph-recovery configmap
    update_status() {
      check_failure
      local status="$1"
      local patch=$(printf '{"data": {"status": "%s"}}' "$status")
      exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery --type=merge -p "$patch"
    }

    # When a failure occurs, the status is changed to 'recovery-failed'
    # and the reason is set in the 'failure' field.
    fail() {
      if ! check_status "recovery-failed"; then
        failure="$@"
        json_payload=$(jq -n --arg failure "$failure" --arg status "recovery-failed" '{data: {failure: $failure, status: $status}}')
        exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery --patch "$json_payload"
      fi
      exit 0
    }

    # Checks if the status is 'recovery-failed', if so, the pod is terminated.
    check_failure() {
      if check_status "recovery-failed"; then
        echo "Recovery failed! Exiting.."
        exit 0
      fi
    }

  operator.sh: |-
    #!/bin/bash
    source /tmp/mount/common.sh
    set -x

    # Sets epoch and session_timeout of the given filesystem
    get_fsmap_info() {
      local fs_dump
      exec_ceph_cmd fs_dump ceph fs dump --format json
      fs_dump=$(echo "${fs_dump}" | grep '^{')
      epoch=$(echo "${fs_dump}" | jq -r '.epoch // empty')
      session_timeout=$(echo "${fs_dump}" | jq -r --arg fs "$1" \
          '.filesystems[] | select(.mdsmap.fs_name == $fs) | .mdsmap.session_timeout // empty')
    }

    # Raises the FSMap epoch up to the target (optional)
    raise_fsmap_epoch() {
      local fs_name="$1"
      local target="$2"
      local epoch session_timeout orig_timeout value prev i round failed=false
      local CEPH_CMD_OPTIONAL=true

      get_fsmap_info ${fs_name}
      if [ -z "${epoch}" ] || [ -z "${session_timeout}" ]; then
        echo "WARNING: unable to get the FSMap epoch. Skipping the FSMap epoch raise."
        return 0
      fi

      if [ "${epoch}" -ge "${target}" ]; then
        echo "FSMap epoch ${epoch} is already above the mds incarnations kept in the OSDs (target ${target})."
        return 0
      fi
      echo "FSMap epoch before: ${epoch}, target: ${target} ($(date '+%H:%M:%S.%N'))"

      # Speeds up the FSMap changes
      trap 'timeout 30 ceph config rm mon paxos_propose_interval' EXIT
      exec_ceph_cmd ceph config set mon paxos_propose_interval 0.01

      # Each session_timeout change creates a new epoch
      orig_timeout=${session_timeout}
      value=${orig_timeout}
      for round in {1..3}; do
        prev=${epoch}
        for i in $(seq ${epoch} $((target - 1))); do
          [ "${value}" == "${orig_timeout}" ] && value=$((orig_timeout + 1)) || value=${orig_timeout}
          if ! exec_ceph_cmd ceph fs set ${fs_name} session_timeout ${value}; then
            failed=true
            break
          fi
        done
        get_fsmap_info ${fs_name}
        if [ "${failed}" == true ] || [ -z "${epoch}" ] || [ "${epoch}" -ge "${target}" ] || [ "${epoch}" -le "${prev}" ]; then
          break
        fi
      done
      if [ "${value}" != "${orig_timeout}" ]; then
        exec_ceph_cmd ceph fs set ${fs_name} session_timeout ${orig_timeout}
      fi

      if [ -z "${epoch}" ] || [ "${epoch}" -lt "${target}" ]; then
        echo "WARNING: FSMap epoch ${epoch} did not reach the target ${target}."
      fi
      echo "FSMap epoch after: ${epoch} ($(date '+%H:%M:%S.%N'))"
      exec_ceph_cmd ceph config rm mon paxos_propose_interval
      trap - EXIT
    }

    # Check if there was any recovery failure
    check_failure

    # Ensures operator is not running during cephfs recovery
    kubectl_scale_deployment operator=rook app=rook-ceph-operator 0

    # Check if the monstore needs to be rebuilt
    if check_status "recovery-pending rebuilding-monstore"; then
      update_status "rebuilding-monstore"
      wait_job_complete app=rook-ceph-recovery-monstore-rebuild

      if [ "${RECOVERY_TYPE}" == "SINGLE_HOST" ]; then
        update_status "cephfs-recovery-pending"
      elif [ "${HAS_OSD_KEYRING_UPDATE_JOB}" == true ]; then
        update_status "osd-keyring-update-pending"
      else
        update_status "mon-cleanup-pending"
      fi
    fi

    # Check if the OSD keyring needs to be updated
    if check_status "osd-keyring-update-pending updating-osd-keyring"; then
      update_status "updating-osd-keyring"
      wait_job_complete app=rook-ceph-recovery-osd-keyring-update
      update_status "mon-cleanup-pending"
    fi

    # Check if the mon needs cleaning
    if check_status "mon-cleanup-pending cleaning-mon"; then
      update_status "cleaning-mon"
      wait_job_complete app=rook-ceph-recovery-mon-cleanup

      if [ "${HAS_MON_FLOAT}" == true ]; then
        kubectl_scale_deployment mon=float 1
      fi

      update_status "cephfs-recovery-pending"
    fi

    # Check if cephfs needs to be recovered
    if check_status "cephfs-recovery-pending recovering-cephfs"; then
      update_status "recovering-cephfs"

      # Ensures required pods are running
      kubectl_scale_deployment app=rook-ceph-mon 1
      kubectl_scale_deployment app=rook-ceph-osd 1
      kubectl_scale_deployment app=rook-ceph-mgr 1

      # Ensures mds is not running during cephfs recovery
      kubectl_scale_deployment app=rook-ceph-mds 0

      exec_ceph_cmd ceph -s

      exec_k8s_cmd CEPHFS_SC kubectl get storageclasses -o jsonpath='{range .items[?(@.provisioner=="rook-ceph.cephfs.csi.ceph.com")]}{.metadata.name}{" "}{end}'

      exec_k8s_cmd RECOVERY_DATA kubectl -n rook-ceph get configmap rook-ceph-recovery -o json
      MAX_MDS_INC=$(echo "${RECOVERY_DATA}" | jq -r '[.data | to_entries[] | select(.key | startswith("mds_max_incarnation_")) | .value | tonumber] | max // 0')
      echo "Highest mds incarnation kept in the OSDs: ${MAX_MDS_INC}"

      for SC in $CEPHFS_SC; do
        FS_NAME="kube-${SC}"
        DATA_POOL_NAME="kube-${SC}-data"
        METADATA_POOL_NAME="kube-${SC}-metadata"

        # Use existing metadata/data pools to recover cephfs
        exec_ceph_cmd ceph fs new ${FS_NAME} ${METADATA_POOL_NAME} ${DATA_POOL_NAME} --force

        # Recover MDS state from filesystem
        exec_ceph_cmd ceph fs reset ${FS_NAME} --yes-i-really-mean-it

        # Wait to ensure reset propagation
        exec_k8s_cmd MONS kubectl -n rook-ceph get pods -l app=rook-ceph-mon -o name
        MON_COUNT=$(echo "$MONS" | wc -w)
        if [ "$MON_COUNT" -le 3 ]; then
            sleep 15
        else
            sleep 30
        fi

        # Try to recover from some common errors
        exec_ceph_cmd cephfs-journal-tool --rank=${FS_NAME}:0 event recover_dentries summary
        exec_ceph_cmd cephfs-journal-tool --rank=${FS_NAME}:0 journal reset --yes-i-really-really-mean-it
        exec_ceph_cmd cephfs-table-tool ${FS_NAME}:0 reset session
        exec_ceph_cmd cephfs-table-tool ${FS_NAME}:0 reset snap
        exec_ceph_cmd cephfs-table-tool ${FS_NAME}:0 reset inode

        # Check if there are any VolumeSnapshotContent with cephfs driver
        if exec_k8s_cmd kubectl get volumesnapshotcontents \
                -o custom-columns="DRIVER:spec.driver" | grep -q "cephfs.csi.ceph.com"; then

            # The cephfs-data-scan command needs to be run more than once
            # to ensure that all issues are fixed.
            while true
            do
            exec_ceph_cmd OUTPUT cephfs-data-scan scan_links --filesystem ${FS_NAME}
            # If the command fails or returns empty, it should exit the loop.
            if [ $? -ne 0 ] || [ -z "$OUTPUT" ]; then
                break
            fi
            sleep 1
            done
        fi

        raise_fsmap_epoch ${FS_NAME} $((MAX_MDS_INC + 1))
      done

      # Avoids a failover when the operator sets the mds affinity
      exec_k8s_cmd MDS_NAMES kubectl -n rook-ceph get deployment -l app=rook-ceph-mds -o jsonpath='{range .items[*]}{.metadata.labels.mds}{" "}{end}'
      for SC in $CEPHFS_SC; do
        for MDS in $MDS_NAMES; do
          if [[ "$MDS" =~ ^kube-${SC}-[a-z]+$ ]]; then
            exec_ceph_cmd ceph config set mds.${MDS} mds_join_fs kube-${SC}
          fi
        done
      done

      # Start one mds first, so it takes the rank alone
      for SC in $CEPHFS_SC; do
        FIRST_MDS=$(echo ${MDS_NAMES} | tr ' ' '\n' | grep -E "^kube-${SC}-[a-z]+$" | sort | head -1)
        if [ -z "${FIRST_MDS}" ]; then
          continue
        fi
        kubectl_scale_deployment app=rook-ceph-mds,mds=${FIRST_MDS} 1
        MDS_ACTIVE=false
        for i in {1..30}; do
          exec_ceph_cmd MDS_STAT ceph mds stat
          if [[ "$MDS_STAT" =~ "${FIRST_MDS}=up:active" ]]; then
            MDS_ACTIVE=true
            break
          fi
          sleep 5
        done
        if [ "${MDS_ACTIVE}" == false ]; then
          echo "WARNING: mds ${FIRST_MDS} did not become active. Starting the remaining mds."
        fi
      done

      # Start the remaining mds
      kubectl_scale_deployment app=rook-ceph-mds 1
      exec_ceph_cmd ceph -s

      if [ "${RECOVERY_TYPE}" == "OSD_ONLY" ]; then
        update_status "mon-rollback-pending"
      else
        update_status "cephfs-recovery-completed"
      fi
    fi

    # Checks if mon needs to be returned to the source host
    if check_status "mon-rollback-pending rolling-back-mon"; then
      # Avoid the warning message 'mon is allowing insecure global_id reclaim'
      exec_ceph_cmd ceph config set mon mon_warn_on_insecure_global_id_reclaim false
      exec_ceph_cmd ceph config set mon mon_warn_on_insecure_global_id_reclaim_allowed false

      # Avoid the message that the daemon recently crashed
      warn_recent_interval=$(exec_ceph_cmd ceph config get mgr mgr/crash/warn_recent_interval || echo 0)
      exec_ceph_cmd ceph config set mgr mgr/crash/warn_recent_interval 0
      exec_ceph_cmd ceph crash archive-all

      # Wait HEALTH_OK for 5 minutes. If the timeout is reached,
      # the process will continue anyway, as this final step is unlikely to cause problems.
      for i in {1..60}
      do
        if exec_ceph_cmd ceph health | grep "HEALTH_OK"; then
          break
        fi
        sleep 5
      done

      update_status "rolling-back-mon"
      wait_job_complete app=rook-ceph-recovery-mon-rollback

      # Delete mon data left on host
      rm -rf /var/lib/rook/mon-*

      # Reset previously changed configs
      exec_ceph_cmd ceph config set mon mon_warn_on_insecure_global_id_reclaim true
      exec_ceph_cmd ceph config set mon mon_warn_on_insecure_global_id_reclaim_allowed true
      exec_ceph_cmd ceph config set mgr mgr/crash/warn_recent_interval $warn_recent_interval

      update_status "mon-rollback-completed"
    fi

    kubectl_scale_deployment operator=rook app=rook-ceph-operator 1
    exec_ceph_cmd ceph -s

    echo "rook-ceph recovery completed successfully."
    update_status "recovery-completed"
    exit 0

  monstore_rebuild.sh: |-
    #!/bin/bash
    set -x

    source /tmp/mount/common.sh

    # Writes an empty FSMap with the given epoch in the offline monstore (optional)
    write_fsmap_epoch() {
      local store="$1"
      local epoch="$2"
      local fsmap=/tmp/fsmap.bin
      local fsmap_dump monstore_out hex
      local CEPH_CMD_OPTIONAL=true CEPH_CMD_TIMEOUT=180

      rm -rf ${store}/store.db.orig
      cp -a ${store}/store.db ${store}/store.db.orig

      # The epoch is encoded after the 6 bytes header
      if ! exec_ceph_cmd ceph-dencoder type FSMap encode export ${fsmap}; then
        echo "WARNING: unable to create the FSMap. Skipping the FSMap epoch."
        return 1
      fi
      hex=$(printf '\\x%02x\\x%02x\\x%02x\\x%02x' $((epoch & 255)) $(((epoch >> 8) & 255)) \
          $(((epoch >> 16) & 255)) $(((epoch >> 24) & 255)))
      printf "${hex}" | dd of=${fsmap} bs=1 seek=6 count=4 conv=notrunc status=none
      exec_ceph_cmd fsmap_dump ceph-dencoder type FSMap import ${fsmap} decode dump_json
      if [ "$(echo "${fsmap_dump}" | jq -r '.epoch' 2>/dev/null)" != "${epoch}" ]; then
        echo "WARNING: invalid FSMap created. Skipping the FSMap epoch."
        return 1
      fi

      if ! exec_ceph_cmd ceph-kvstore-tool rocksdb ${store}/store.db set mdsmap ${epoch} in ${fsmap} || \
         ! exec_ceph_cmd ceph-kvstore-tool rocksdb ${store}/store.db set mdsmap last_committed ver ${epoch} || \
         ! exec_ceph_cmd ceph-kvstore-tool rocksdb ${store}/store.db set mdsmap first_committed ver ${epoch} || \
         ! exec_ceph_cmd monstore_out ceph-monstore-tool ${store} get mdsmap -- --readable || \
         ! echo "${monstore_out}" | grep -qx "e${epoch}"; then
        echo "WARNING: unable to write the FSMap in the monstore. Skipping the FSMap epoch."
        rm -rf ${store}/store.db
        cp -a ${store}/store.db.orig ${store}/store.db
        return 1
      fi
      echo "FSMap created in the monstore with epoch ${epoch}"
    }

    wait_for_status "rebuilding-monstore"

    if [ "${RECOVERY_TYPE}" != "SINGLE_HOST" ]; then
      kubectl_scale_deployment app=rook-ceph-mon mon=${MON_NAME} 0

      # It takes data from the monitors and stores it so that it can be used at the end of the process.
      # It will always check the data stored in the rook-ceph-recovery configmap first,
      # as the data there will be intact in a situation where this job was previously stopped.

      exec_k8s_cmd DATA_MON_ENDPOINTS kubectl -n rook-ceph get configmap rook-ceph-recovery -o jsonpath='{.data.mon_endpoints}'
      if [ -z "${DATA_MON_ENDPOINTS}" ]; then
        exec_k8s_cmd DATA_MON_ENDPOINTS kubectl -n rook-ceph get configmap rook-ceph-mon-endpoints -o jsonpath='{.data.data}'
        exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery -p '{"data": {"mon_endpoints": "'"${DATA_MON_ENDPOINTS}"'"}}'
      fi

      exec_k8s_cmd DATA_MON_HOST kubectl -n rook-ceph get configmap rook-ceph-recovery -o jsonpath='{.data.mon_host}'
      if [ -z "${DATA_MON_HOST}" ]; then
        exec_k8s_cmd DATA_MON_HOST kubectl -n rook-ceph get secret rook-ceph-config -o jsonpath='{.data.mon_host}'
        exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery -p '{"data": {"mon_host": "'"${DATA_MON_HOST}"'"}}'
      fi

      exec_k8s_cmd DATA_MON_INIT kubectl -n rook-ceph get configmap rook-ceph-recovery -o jsonpath='{.data.mon_initial_members}'
      if [ -z "${DATA_MON_INIT}" ]; then
        exec_k8s_cmd DATA_MON_INIT kubectl -n rook-ceph get secret rook-ceph-config -o jsonpath='{.data.mon_initial_members}'
        exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-recovery -p '{"data": {"mon_initial_members": "'"${DATA_MON_INIT}"'"}}'
      fi

      # For IPv4
      exec_k8s_cmd MON_HOST_ADDR kubectl -n rook-ceph get service rook-ceph-mon-${MON_NAME} -o jsonpath='{.spec.clusterIP}'
      mon_host="[v2:${MON_HOST_ADDR}:3300,v1:${MON_HOST_ADDR}:6789]"

      # For IPv6
      exec_k8s_cmd IP_FAMILY kubectl -n rook-ceph get service rook-ceph-mon-${MON_NAME} -o jsonpath='{.spec.ipFamilies[0]}'
      if [ "$IP_FAMILY" == "IPv6" ]; then
        MON_HOST_ADDR="[$MON_HOST_ADDR]"
        mon_host="v2:${MON_HOST_ADDR}:3300,v1:${MON_HOST_ADDR}:6789"
      fi

      # Change the configmap and secret with only the host data to have quorum.
      exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-mon-endpoints -p '{"data": {"data": "'"${MON_NAME}"'='"${MON_HOST_ADDR}"':6789"}}'
      exec_k8s_cmd kubectl -n rook-ceph patch secret rook-ceph-config -p '{"stringData": {"mon_host": "'"${mon_host}"'", "mon_initial_members": "'"${MON_NAME}"'"}}'

      # If the host only has OSD, it means it needs to "steal" the monitor from another host.
      if [ "${RECOVERY_TYPE}" == "OSD_ONLY" ]; then
        exec_k8s_cmd kubectl label nodes ${HOSTNAME} ceph-mgr-placement=enabled --overwrite
        exec_k8s_cmd kubectl label nodes ${HOSTNAME} ceph-mon-placement=enabled --overwrite
        exec_k8s_cmd kubectl label nodes ${MON_HOSTNAME} ceph-mgr-placement-
        exec_k8s_cmd kubectl label nodes ${MON_HOSTNAME} ceph-mon-placement-
        exec_k8s_cmd kubectl -n rook-ceph patch deployment rook-ceph-mon-${MON_NAME} -p '{"spec": {"template": {"spec": {"nodeSelector": {"kubernetes.io/hostname": "'"${HOSTNAME}"'"}}}}}'
      fi

      if [ "${HAS_MON_FLOAT}" == true ]; then
        rm -rf /var/lib/rook/mon-float/mon-float
      fi

      kubectl_scale_deployment app=rook-ceph-mon mon=${MON_NAME} 1
    fi

    exec_ceph_cmd ceph -s

    exec_k8s_cmd MDS_NAME kubectl -n rook-ceph get pods -l app=rook-ceph-mds --field-selector spec.nodeName=${HOSTNAME} --no-headers -o custom-columns=":metadata.labels.mds" | tr '\n' ','
    exec_k8s_cmd MGR_NAME kubectl -n rook-ceph get pods -l app=rook-ceph-mgr --field-selector spec.nodeName=${HOSTNAME} --no-headers -o custom-columns=":metadata.labels.mgr"

    if [ -n "${MDS_NAME}" ]; then
      kubectl_scale_deployment app=rook-ceph-mds "mds in (${MDS_NAME})" 0
    else
      kubectl_scale_deployment app=rook-ceph-mds "" 0
    fi

    if [ -n "${MGR_NAME}" ]; then
      kubectl_scale_deployment app=rook-ceph-mgr mgr=${MGR_NAME} 0
    else
      kubectl_scale_deployment app=rook-ceph-mgr "" 0
    fi

    # Ensures mgr and mds keyrings are in ceph auth
    exec_k8s_cmd SECRETS kubectl -n rook-ceph get secrets -o custom-columns=:metadata.name
    for SECRET in $(echo "$SECRETS" | grep -E "rook-ceph-(mgr|mds)"); do
      if exec_ceph_cmd ceph auth ls | grep -vq "$SECRET"; then
        keyring_file="/tmp/${SECRET}"
        exec_k8s_cmd kubectl -n rook-ceph get secret "${SECRET}" -o jsonpath='{.data.keyring}' | base64 -d > ${keyring_file}
        exec_ceph_cmd ceph auth import -i $keyring_file
      fi
    done

    rm -rf /tmp/monstore
    mkdir -p /tmp/monstore

    # Ensures there is the "osd_data" file, which is generated by the init container.
    for i in {1..60}
    do
      if [ -f /tmp/ceph/osd_data ]; then
        break
      elif [ $i -eq 60 ]; then
        fail "Unable to get OSDs data from ${HOSTNAME}."
      fi
      sleep 5
    done

    # If there is no OSD, recovery will fail
    if [ "$(cat /tmp/ceph/osd_data)" == "{}" ]; then
      fail "No OSD found on ${HOSTNAME}."
    fi

    if [ "${HAS_OSD_KEYRING_UPDATE_JOB}" == true ]; then
      kubectl_scale_deployment app=rook-ceph-osd,topology-location-host!=${HOSTNAME} "" 0
    fi

    # Get the cluster fsid
    exec_k8s_cmd FSID_B64 kubectl -n rook-ceph get secret rook-ceph-mon -o jsonpath="{.data.fsid}"
    FSID=$(echo "$FSID_B64" | base64 -d)

    CLUSTER_HAS_OSD=false

    # Highest mds incarnation in the PG log of the OSDs on this host
    MAX_MDS_INC=0
    for row in $(cat /tmp/ceph/osd_data | jq -r '.[] | @base64'); do
      _jq() {
        echo "${row}" | base64 -di | jq -r "${1}"
      }
      ceph_fsid=$(_jq '.ceph_fsid')
      osd_id=$(_jq '.osd_id')
      osd_uuid=$(_jq '.osd_uuid')
      osd_device=$(_jq '.device')

      # If the ceph_fsid associated with the OSD is different from the cluster, skip that OSD.
      if [ "$FSID" != "$ceph_fsid" ]; then
        echo "ceph_fsid mismatch (osd.${osd_id}): cluster=${FSID} != osd=${ceph_fsid}. Skipping.."
        continue
      fi

      CLUSTER_HAS_OSD=true
      OSD_DIR="/var/lib/rook/data/rook-ceph/${ceph_fsid}_${osd_uuid}"

      # Extract the OSD keyring directly from the bluestore label on disk.
      # This avoids depending on the keyring file in the host path, which may
      # be empty if the init container "cephx-keyring-update" overwrote it
      # while the cluster was not yet accessible.
      OSD_KEYRING=""
      for i in {1..60}
      do
        OSD_KEYRING=$(ceph-bluestore-tool show-label --dev ${osd_device} | jq -r '.[].osd_key')
        if [ -n "${OSD_KEYRING}" ]; then
          break
        elif [ $i -eq 60 ]; then
          fail "Unable to get osd.${osd_id} keyring from bluestore label on ${osd_device} (${HOSTNAME})."
        fi
        sleep 5
      done

      kubectl_scale_deployment osd=${osd_id} 0

      # Create a file containing the keyring
      cat > /tmp/osd.${osd_id}.keyring << EOF
    [osd.${osd_id}]
            key = ${OSD_KEYRING}
            caps mgr = "allow profile osd"
            caps mon = "allow profile osd"
            caps osd = "allow *"
    EOF

      # Ensures ceph has the correct OSD keyring
      while true
      do
        exec_ceph_cmd ceph auth import -i /tmp/osd.${osd_id}.keyring
        exec_ceph_cmd key ceph auth get-key osd.${osd_id}
        if [ "$key" == "${OSD_KEYRING}" ]; then
          break
        fi
        sleep ${TIME_RETRY}
      done

      kubectl_scale_deployment osd=${osd_id} 1

      # The OSD must reach Running so it rewrites a synced keyring in the data dir.
      exec_k8s_cmd kubectl -n rook-ceph wait --for=condition=Ready pod -l osd=${osd_id} --timeout=60s

      # Wait until the OSD data dir keyring matches the key imported into the mon;
      # otherwise update-mon-db authenticates as osd.${osd_id} with a stale key (cephx -13).
      for i in {1..60}
      do
        if grep -qF "${OSD_KEYRING}" ${OSD_DIR}/keyring 2>/dev/null; then
          break
        elif [ ! -s ${OSD_DIR}/keyring ]; then
          echo "osd.${osd_id}: ${OSD_DIR}/keyring not present yet; retrying.."
          [ $i -eq 60 ] && fail "The osd.${osd_id} on ${HOSTNAME} did not become ready."
        else
          echo "osd.${osd_id}: ${OSD_DIR}/keyring does not match the imported key yet; retrying.."
          [ $i -eq 60 ] && fail "osd.${osd_id} keyring in ${OSD_DIR} did not sync on ${HOSTNAME}."
        fi
        sleep 5
      done

      kubectl_scale_deployment osd=${osd_id} 0

      # Give the OSD time to release the BlueStore device before running the tool.
      sleep 5

      # Updates the monitor database with OSD data
      exec_ceph_cmd ceph-objectstore-tool --type bluestore --data-path ${OSD_DIR} --op update-mon-db --mon-store-path /tmp/monstore

      update_max_mds_incarnation ${OSD_DIR}
      echo "Highest mds incarnation in the PG log up to osd.${osd_id}: ${MAX_MDS_INC}"
    done

    # If no OSD with the cluster fsid was found,
    # the recovery process should be stopped.
    if [ "${CLUSTER_HAS_OSD}" == false ]; then
      fail "No OSD belonging to the cluster was found on ${HOSTNAME}."
    fi

    save_max_mds_incarnation ${MAX_MDS_INC}

    exec_ceph_cmd ceph auth export -o /tmp/export.keyring

    # If the monmap.bin is not found, get the monmap from the env.
    if [ ! -f /tmp/ceph/monmap.bin ]; then
      echo "${MONMAP}" | base64 -d > /tmp/ceph/monmap.bin
    fi

    # Rebuilding monitor data
    exec_ceph_cmd ceph-monstore-tool /tmp/monstore rebuild -- --keyring /tmp/export.keyring --monmap /tmp/ceph/monmap.bin

    # Create the FSMap above the mds incarnations kept in the OSDs
    FSMAP_WRITTEN=false
    if [ "${MAX_MDS_INC}" -gt 0 ] && write_fsmap_epoch /tmp/monstore $((MAX_MDS_INC + 1)); then
      FSMAP_WRITTEN=true
    fi

    exec_ceph_cmd ceph -s

    kubectl_scale_deployment app=rook-ceph-osd 0
    kubectl_scale_deployment app=rook-ceph-mon 0

    # Restore store.db from monstore
    rm -rf /var/lib/rook/data/mon-${MON_NAME}/data/store.db
    cp -ar /tmp/monstore/store.db /var/lib/rook/data/mon-${MON_NAME}/data

    kubectl_scale_deployment mon=${MON_NAME} 1

    # Fall back to the monstore without FSMap if the mon does not respond
    if [ "${FSMAP_WRITTEN}" == true ] && ! CEPH_CMD_OPTIONAL=true CEPH_CMD_TIMEOUT=30 exec_ceph_cmd ceph fs dump; then
      echo "WARNING: the monitor is not responding with the created FSMap. Restoring the monstore without it."
      kubectl_scale_deployment mon=${MON_NAME} 0
      rm -rf /var/lib/rook/data/mon-${MON_NAME}/data/store.db
      cp -ar /tmp/monstore/store.db.orig /var/lib/rook/data/mon-${MON_NAME}/data/store.db
      kubectl_scale_deployment mon=${MON_NAME} 1
    fi

    kubectl_scale_deployment app=rook-ceph-osd,topology-location-host=${HOSTNAME} 1
    kubectl_scale_deployment app=rook-ceph-mgr 1

    exec_ceph_cmd ceph -s

    for i in {1..10}
    do
      echo "Waiting for rook-ceph-mgr to detect pools..."
      if timeout 30 ceph osd pool stats; then
        echo "Pools detected by rook-ceph-mgr."
        break
      fi
    done

    # Set the original configmap and secret data
    if [ "${RECOVERY_TYPE}" != "SINGLE_HOST" ]; then
      kubectl_scale_deployment app=rook-ceph-mon mon=${MON_NAME} 0
      exec_k8s_cmd kubectl -n rook-ceph patch configmap rook-ceph-mon-endpoints -p '{"data": {"data": "'"${DATA_MON_ENDPOINTS}"'"}}'
      exec_k8s_cmd kubectl -n rook-ceph patch secret rook-ceph-config -p '{"data": {"mon_host": "'"${DATA_MON_HOST}"'"}}'
      exec_k8s_cmd kubectl -n rook-ceph patch secret rook-ceph-config -p '{"data": {"mon_initial_members": "'"${DATA_MON_INIT}"'"}}'
      kubectl_scale_deployment mon=${MON_NAME} 1
    fi

    exec_ceph_cmd ceph -s

    echo "monstore rebuild completed successfully."
    exit 0

  osd_keyring_update.sh: |-
    #!/bin/bash
    set -x

    source /tmp/mount/common.sh

    wait_for_status "updating-osd-keyring"

    # Ensures there is the "osd_data" file, which is generated by the init container.
    for i in {1..60}
    do
      if [ -f /tmp/ceph/osd_data ]; then
        break
      elif [ $i -eq 60 ]; then
        fail "Unable to get OSDs data from ${HOSTNAME}."
      fi
      sleep 5
    done

    # If there is no OSD, recovery will fail
    if [ "$(cat /tmp/ceph/osd_data)" == "{}" ]; then
      fail "No OSD found on ${HOSTNAME}."
    fi

    # Ensures that all OSD deployments on this host are running.
    kubectl_scale_deployment app=rook-ceph-osd,topology-location-host=${HOSTNAME} "" 1

    # Get the cluster fsid
    exec_k8s_cmd FSID_B64 kubectl -n rook-ceph get secret rook-ceph-mon -o jsonpath="{.data.fsid}"
    FSID=$(echo "$FSID_B64" | base64 -d)

    CLUSTER_HAS_OSD=false

    # Highest mds incarnation in the PG log of the OSDs on this host
    MAX_MDS_INC=0
    for row in $(cat /tmp/ceph/osd_data | jq -r '.[] | @base64'); do
      _jq() {
        echo "${row}" | base64 -di | jq -r "${1}"
      }
      ceph_fsid=$(_jq '.ceph_fsid')
      osd_id=$(_jq '.osd_id')
      osd_uuid=$(_jq '.osd_uuid')
      osd_device=$(_jq '.device')

      # If the ceph_fsid associated with the OSD is different from the cluster, skip that OSD.
      if [ "$FSID" != "$ceph_fsid" ]; then
        echo "ceph_fsid mismatch (osd.${osd_id}): cluster=${FSID} != osd=${ceph_fsid}. Skipping.."
        continue
      fi

      # This means this cluster has OSD
      CLUSTER_HAS_OSD=true

      # Extract the OSD keyring directly from the bluestore label on disk.
      # This avoids depending on the keyring file in the host path, which may
      # be empty if the init container "cephx-keyring-update" overwrote it
      # while the cluster was not yet accessible.
      OSD_KEYRING=""
      for i in {1..60}
      do
        OSD_KEYRING=$(ceph-bluestore-tool show-label --dev ${osd_device} | jq -r '.[].osd_key')
        if [ -n "${OSD_KEYRING}" ]; then
          break
        elif [ $i -eq 60 ]; then
          fail "Unable to get osd.${osd_id} keyring from bluestore label on ${osd_device} (${HOSTNAME})."
        fi
        sleep 5
      done

      kubectl_scale_deployment osd=${osd_id} 0

      # Create a file containing the keyring
      cat > /tmp/osd.${osd_id}.keyring << EOF
    [osd.${osd_id}]
            key = ${OSD_KEYRING}
            caps mgr = "allow profile osd"
            caps mon = "allow profile osd"
            caps osd = "allow *"
    EOF

      # Ensures ceph has the correct OSD keyring
      while true
      do
        exec_ceph_cmd ceph auth import -i /tmp/osd.${osd_id}.keyring
        exec_ceph_cmd key ceph auth get-key osd.${osd_id}
        if [ "$key" == "${OSD_KEYRING}" ]; then
          break
        fi
        sleep ${TIME_RETRY}
      done

      # The OSD dir is only activated after the OSD starts
      OSD_DIR=/var/lib/rook/rook-ceph/${ceph_fsid}_${osd_uuid}
      if [ ! -e ${OSD_DIR}/block ]; then
        kubectl_scale_deployment osd=${osd_id} "" 1
        for i in {1..60}; do
          [ -e ${OSD_DIR}/block ] && break
          sleep 5
        done
        kubectl_scale_deployment osd=${osd_id} 0
      fi

      if [ -e ${OSD_DIR}/block ]; then
        update_max_mds_incarnation ${OSD_DIR}
        echo "Highest mds incarnation in the PG log up to osd.${osd_id}: ${MAX_MDS_INC}"
      else
        echo "WARNING: osd.${osd_id} was not activated. Skipping its mds incarnation check."
      fi

      kubectl_scale_deployment osd=${osd_id} 1
    done

    # If no OSD with the cluster fsid was found,
    # the recovery process should be stopped.
    if [ "${CLUSTER_HAS_OSD}" == false ]; then
      fail "No OSD belonging to the cluster was found on ${HOSTNAME}."
    fi

    save_max_mds_incarnation ${MAX_MDS_INC}

    echo "osd keyring updated completed successfully."
    exit 0

  mon_cleanup.sh: |-
    #!/bin/bash
    set -x

    source /tmp/mount/common.sh

    wait_for_status "cleaning-mon"

    kubectl_scale_deployment mon=${MON_NAME} 0

    rm -rf /var/lib/rook/data/mon-${MON_NAME}
    if [ "${HAS_MON_FLOAT}" == true ]; then
      rm -rf /var/lib/rook/mon-float/mon-float
    fi

    kubectl_scale_deployment mon=${MON_NAME} 1

    echo "mon cleaning completed successfully."
    exit 0

  mon_rollback.sh: |-
    #!/bin/bash
    set -x

    source /tmp/mount/common.sh

    wait_for_status "rolling-back-mon"

    # Get the names of the "stolen" mds and mgr
    exec_k8s_cmd MDS_NAME kubectl -n rook-ceph get pods -l app=rook-ceph-mds --field-selector spec.nodeName=${RECOVERY_HOSTNAME} --no-headers -o custom-columns=":metadata.labels.mds"
    exec_k8s_cmd MGR_NAME kubectl -n rook-ceph get pods -l app=rook-ceph-mgr --field-selector spec.nodeName=${RECOVERY_HOSTNAME} --no-headers -o custom-columns=":metadata.labels.mgr"

    kubectl_scale_deployment mds=${MDS_NAME} 0
    kubectl_scale_deployment mgr=${MGR_NAME} 0
    kubectl_scale_deployment mon=${MON_NAME} 0

    rm -rf /var/lib/rook/mon-${MON_NAME}

    # Undo what was done in the monstore rebuild
    exec_k8s_cmd kubectl -n rook-ceph patch deployment rook-ceph-mon-${MON_NAME} -p '{"spec": {"template": {"spec": {"nodeSelector": {"kubernetes.io/hostname": "'"${HOSTNAME}"'"}}}}}'
    exec_k8s_cmd kubectl label nodes ${HOSTNAME} ceph-mgr-placement=enabled --overwrite
    exec_k8s_cmd kubectl label nodes ${HOSTNAME} ceph-mon-placement=enabled --overwrite
    exec_k8s_cmd kubectl label nodes ${RECOVERY_HOSTNAME} ceph-mgr-placement-
    exec_k8s_cmd kubectl label nodes ${RECOVERY_HOSTNAME} ceph-mon-placement-

    kubectl_scale_deployment mon=${MON_NAME} 1
    kubectl_scale_deployment mgr=${MGR_NAME} 1
    kubectl_scale_deployment mds=${MDS_NAME} 1

    echo "mon rollback completed successfully."
    exit 0

  wait_ceph_ready.sh: |-
    #!/bin/bash
    set -x

    echo "Waiting for ceph to become responsive..."
    until ceph -s; do
      echo "Ceph is not ready yet. Retrying in 10 seconds..."
      sleep 10
    done
    echo "Ceph is responsive."

  status: "recovery-pending"

  failure: ""
