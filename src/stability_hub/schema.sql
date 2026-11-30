-- SQLite objects from a fresh be5e9ca database at schema 23.
-- Application data is initialized by the store.

CREATE TABLE documents (sha256 TEXT PRIMARY KEY, filename TEXT NOT NULL, stored_path TEXT NOT NULL);

CREATE TABLE imports (
            id TEXT PRIMARY KEY, document_hash TEXT NOT NULL REFERENCES documents(sha256),
            project TEXT NOT NULL, config_json TEXT NOT NULL, context_json TEXT NOT NULL,
            summary_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(document_hash, project));

CREATE TABLE observations (
            id TEXT PRIMARY KEY, import_id TEXT NOT NULL REFERENCES imports(id),
            raw_json TEXT NOT NULL, record_json TEXT, slot_id TEXT,
            status TEXT NOT NULL, issue_code TEXT, detail TEXT NOT NULL, prior_id TEXT);

CREATE INDEX observations_slot ON observations(slot_id);

CREATE TABLE effective (
            slot_id TEXT PRIMARY KEY, observation_id TEXT NOT NULL REFERENCES observations(id));

CREATE TABLE exports (
            id TEXT PRIMARY KEY, project TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            state TEXT NOT NULL, output_path TEXT NOT NULL, detail TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY CHECK(version > 0),
            description TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE workflow_projects (
        project TEXT PRIMARY KEY, config_json TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0), startup_config_json TEXT, purpose TEXT NOT NULL DEFAULT 'formal' CHECK(purpose IN ('formal','sandbox')));

CREATE TABLE workflow_uploads (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
        project TEXT NOT NULL REFERENCES workflow_projects(project),
        source_hash TEXT NOT NULL REFERENCES documents(sha256), filename TEXT NOT NULL,
        context_json TEXT NOT NULL, uploaded_by TEXT NOT NULL,
        uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, client_key TEXT NOT NULL, request_hash TEXT NOT NULL, interpretation_config_json TEXT, workflow_version INTEGER NOT NULL DEFAULT 4,
        UNIQUE(project,uploaded_by,client_key), UNIQUE(id,project));

CREATE TABLE workflow_detections (
        id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project), source_number TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(id,project));

CREATE TABLE workflow_candidates (
        id TEXT PRIMARY KEY, project TEXT NOT NULL, upload_id TEXT NOT NULL,
        raw_json TEXT NOT NULL, corrections_json TEXT NOT NULL DEFAULT '{}',
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
        detection_id TEXT NOT NULL, acknowledge_warning INTEGER NOT NULL DEFAULT 0 CHECK(acknowledge_warning IN (0,1)),
        lifecycle TEXT NOT NULL DEFAULT 'draft' CHECK(lifecycle IN ('draft','submitted','withdrawn')),
        FOREIGN KEY(upload_id,project) REFERENCES workflow_uploads(id,project),
        FOREIGN KEY(detection_id,project) REFERENCES workflow_detections(id,project), UNIQUE(id,project));

CREATE TABLE workflow_versions (
        id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
        slot_id TEXT NOT NULL, record_json TEXT NOT NULL, detection_id TEXT NOT NULL,
        candidate_id TEXT UNIQUE, source_json TEXT NOT NULL, upload_sequence INTEGER NOT NULL CHECK(upload_sequence>=0),
        intent TEXT NOT NULL CHECK(intent IN ('initial','repeat_source','retest','correction','legacy')),
        reason TEXT NOT NULL, references_json TEXT NOT NULL, submitted_by TEXT NOT NULL,
        submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, previous_version_id TEXT,
        FOREIGN KEY(detection_id,project) REFERENCES workflow_detections(id,project),
        FOREIGN KEY(candidate_id,project) REFERENCES workflow_candidates(id,project),
        UNIQUE(project,slot_id,id),
        FOREIGN KEY(project,slot_id,previous_version_id) REFERENCES workflow_versions(project,slot_id,id));

CREATE INDEX workflow_versions_slot ON workflow_versions(project,slot_id,upload_sequence);

CREATE TABLE workflow_version_states (
        version_id TEXT PRIMARY KEY REFERENCES workflow_versions(id),
        state TEXT NOT NULL CHECK(state IN ('pending','confirmed','rejected','withdrawn','legacy')));

CREATE TABLE workflow_adoptions (
        project TEXT NOT NULL, slot_id TEXT NOT NULL, version_id TEXT NOT NULL,
        PRIMARY KEY(project,slot_id),
        FOREIGN KEY(project,slot_id,version_id) REFERENCES workflow_versions(project,slot_id,id));

CREATE TABLE workflow_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL REFERENCES workflow_projects(project),
        subject_id TEXT NOT NULL, action TEXT NOT NULL, actor_id TEXT NOT NULL, reason TEXT NOT NULL,
        detail_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE workflow_requests (
        project TEXT NOT NULL REFERENCES workflow_projects(project), actor_id TEXT NOT NULL,
        client_key TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL,
        PRIMARY KEY(project,actor_id,client_key));

CREATE TABLE workflow_exports (
        id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
        revision INTEGER NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, snapshot_json TEXT NOT NULL,
        created_by TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TRIGGER workflow_versions_immutable BEFORE UPDATE ON workflow_versions
        BEGIN SELECT RAISE(ABORT,'Result versions are immutable'); END;

CREATE TRIGGER workflow_versions_no_delete BEFORE DELETE ON workflow_versions
        BEGIN SELECT RAISE(ABORT,'Result history cannot be deleted'); END;

CREATE TRIGGER workflow_events_immutable BEFORE UPDATE ON workflow_events
        BEGIN SELECT RAISE(ABORT,'Decision history is immutable'); END;

CREATE TRIGGER workflow_events_no_delete BEFORE DELETE ON workflow_events
        BEGIN SELECT RAISE(ABORT,'Decision history cannot be deleted'); END;

CREATE TRIGGER workflow_adoption_insert BEFORE INSERT ON workflow_adoptions
        WHEN COALESCE((SELECT state FROM workflow_version_states WHERE version_id=NEW.version_id),'')
             NOT IN ('confirmed','legacy')
        BEGIN SELECT RAISE(ABORT,'Only confirmed results may be adopted'); END;

CREATE TRIGGER workflow_adoption_update BEFORE UPDATE ON workflow_adoptions
        WHEN COALESCE((SELECT state FROM workflow_version_states WHERE version_id=NEW.version_id),'')
             NOT IN ('confirmed','legacy')
        BEGIN SELECT RAISE(ABORT,'Only confirmed results may be adopted'); END;

CREATE TRIGGER workflow_state_adopted BEFORE UPDATE ON workflow_version_states
        WHEN NEW.state NOT IN ('confirmed','legacy') AND EXISTS
             (SELECT 1 FROM workflow_adoptions WHERE version_id=OLD.version_id)
        BEGIN SELECT RAISE(ABORT,'Cannot invalidate adopted result'); END;

CREATE TRIGGER workflow_state_identity BEFORE UPDATE OF version_id ON workflow_version_states
        BEGIN SELECT RAISE(ABORT,'State identity is immutable'); END;

CREATE TRIGGER workflow_state_history BEFORE DELETE ON workflow_version_states
        BEGIN SELECT RAISE(ABORT,'Result state history cannot be deleted'); END;

CREATE TRIGGER workflow_state_final BEFORE UPDATE OF state ON workflow_version_states
        WHEN OLD.state IN ('confirmed','legacy','rejected','withdrawn') AND NEW.state<>OLD.state
        BEGIN SELECT RAISE(ABORT,'Final result states cannot be reversed'); END;

CREATE TABLE source_imports (id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
       document_hash TEXT NOT NULL REFERENCES documents(sha256), filename TEXT NOT NULL,
       package_json TEXT NOT NULL, request_hash TEXT NOT NULL, created_by TEXT NOT NULL, client_key TEXT NOT NULL,
       created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(project,created_by,client_key));

CREATE TRIGGER source_imports_immutable BEFORE UPDATE ON source_imports BEGIN SELECT RAISE(ABORT,'immutable source'); END;

CREATE TRIGGER source_imports_no_delete BEFORE DELETE ON source_imports BEGIN SELECT RAISE(ABORT,'immutable source'); END;

CREATE TABLE workflow_identity_adoptions (
            project TEXT NOT NULL REFERENCES workflow_projects(project),
            slot_id TEXT NOT NULL, version_id TEXT NOT NULL REFERENCES workflow_versions(id),
            PRIMARY KEY(project,slot_id));

CREATE TABLE workflow_identity_lineage (
            version_id TEXT PRIMARY KEY REFERENCES workflow_versions(id),
            previous_version_id TEXT NOT NULL REFERENCES workflow_versions(id));

CREATE TRIGGER workflow_identity_adoption_insert BEFORE INSERT ON workflow_identity_adoptions
            WHEN NOT EXISTS (SELECT 1 FROM workflow_versions v JOIN workflow_version_states s ON s.version_id=v.id
                             WHERE v.id=NEW.version_id AND v.project=NEW.project AND s.state IN ('confirmed','legacy'))
            BEGIN SELECT RAISE(ABORT,'Only confirmed project results may be logically adopted'); END;

CREATE TRIGGER workflow_identity_adoption_update BEFORE UPDATE ON workflow_identity_adoptions
            WHEN NOT EXISTS (SELECT 1 FROM workflow_versions v JOIN workflow_version_states s ON s.version_id=v.id
                             WHERE v.id=NEW.version_id AND v.project=NEW.project AND s.state IN ('confirmed','legacy'))
            BEGIN SELECT RAISE(ABORT,'Only confirmed project results may be logically adopted'); END;

CREATE TRIGGER workflow_identity_lineage_insert BEFORE INSERT ON workflow_identity_lineage
            WHEN NOT EXISTS (SELECT 1 FROM workflow_versions v JOIN workflow_versions p ON p.project=v.project
                             WHERE v.id=NEW.version_id AND p.id=NEW.previous_version_id AND v.upload_sequence>p.upload_sequence)
            BEGIN SELECT RAISE(ABORT,'Identity lineage requires an earlier version in the same project'); END;

CREATE TRIGGER workflow_identity_lineage_immutable BEFORE UPDATE ON workflow_identity_lineage
            BEGIN SELECT RAISE(ABORT,'Identity lineage is immutable'); END;

CREATE TRIGGER workflow_identity_lineage_no_delete BEFORE DELETE ON workflow_identity_lineage
            BEGIN SELECT RAISE(ABORT,'Identity lineage cannot be deleted'); END;

CREATE INDEX workflow_candidates_upload ON workflow_candidates(upload_id);

CREATE INDEX workflow_events_subject_action ON workflow_events(subject_id,action,sequence);

CREATE INDEX workflow_events_project_action ON workflow_events(project,action,sequence);

CREATE TABLE business_worksheets (
        id TEXT PRIMARY KEY,
        project TEXT NOT NULL REFERENCES workflow_projects(project),
        name TEXT NOT NULL,
        identity_json TEXT NOT NULL,
        start_date TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
        plan_version INTEGER NOT NULL DEFAULT 1 CHECK(plan_version > 0),
        layout_json TEXT NOT NULL DEFAULT '{}', sample_id TEXT REFERENCES sample_entities(id), deleted_at TEXT,
        UNIQUE(project, identity_json)
    );

CREATE INDEX business_worksheets_project ON business_worksheets(project, name);

CREATE TABLE business_worksheet_slots (
        slot_id TEXT PRIMARY KEY,
        sheet_id TEXT NOT NULL REFERENCES business_worksheets(id)
    );

CREATE TABLE business_worksheet_plans (
        sheet_id TEXT NOT NULL REFERENCES business_worksheets(id),
        version INTEGER NOT NULL CHECK(version > 0),
        plan_json TEXT NOT NULL,
        basis TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(sheet_id, version)
    );

CREATE TABLE business_worksheet_leases (
        sheet_id TEXT PRIMARY KEY REFERENCES business_worksheets(id),
        actor_id TEXT NOT NULL,
        actor_name TEXT NOT NULL,
        token_hash TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    );

CREATE TABLE workflow_result_clock (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        sequence INTEGER NOT NULL CHECK(sequence>=0)
    );

CREATE TABLE protocol_drafts (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            source BLOB NOT NULL,
            preview_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE specifications (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, source BLOB NOT NULL, preview_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE worksheet_drafts (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
            name TEXT NOT NULL, draft_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE INDEX worksheet_drafts_project ON worksheet_drafts(project,created_at);

CREATE TABLE sample_entities (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
            batch TEXT NOT NULL, material_stage TEXT NOT NULL, sample_type TEXT NOT NULL,
            presentation TEXT NOT NULL, packaging TEXT NOT NULL, purpose TEXT NOT NULL,
            source TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        , deleted_at TEXT, process_scale TEXT NOT NULL DEFAULT '', batch_phase TEXT NOT NULL DEFAULT '', product_name TEXT NOT NULL DEFAULT '', manufacture_date TEXT NOT NULL DEFAULT '', expiry_date TEXT NOT NULL DEFAULT '', storage_condition TEXT NOT NULL DEFAULT '');

CREATE INDEX sample_entities_batch ON sample_entities(project,batch);

CREATE TABLE coa_sources (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, source BLOB NOT NULL
        );

CREATE TABLE coa_versions (
            sample_id TEXT NOT NULL REFERENCES sample_entities(id),
            specification_id TEXT NOT NULL REFERENCES specifications(id),
            version INTEGER NOT NULL, values_json TEXT NOT NULL, changed_json TEXT NOT NULL,
            source_id TEXT REFERENCES coa_sources(id), actor_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(sample_id,specification_id,version)
        );

CREATE TABLE worksheet_return_sources (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, source BLOB NOT NULL
        );

CREATE TABLE worksheet_result_positions (
            sheet_id TEXT NOT NULL REFERENCES business_worksheets(id),
            row_id TEXT NOT NULL, point_id TEXT NOT NULL,
            slot_id TEXT NOT NULL UNIQUE REFERENCES business_worksheet_slots(slot_id),
            PRIMARY KEY(sheet_id,row_id,point_id)
        );

CREATE TABLE worksheet_position_conflicts (
            sheet_id TEXT NOT NULL REFERENCES business_worksheets(id),
            row_id TEXT NOT NULL, point_id TEXT NOT NULL, slot_id TEXT NOT NULL,
            registered_sheet_id TEXT,
            PRIMARY KEY(sheet_id,row_id,point_id)
        );

CREATE TABLE assay_definitions (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES workflow_projects(project),
            name_zh TEXT NOT NULL, name_en TEXT NOT NULL, method TEXT NOT NULL, method_version TEXT NOT NULL
        , category_code TEXT NOT NULL DEFAULT '', subcategory_code TEXT NOT NULL DEFAULT '', platform_assay_id TEXT NOT NULL DEFAULT '', display_order INTEGER NOT NULL DEFAULT 999, source_origin TEXT NOT NULL DEFAULT 'project_custom');

CREATE TABLE assay_components (
            project TEXT NOT NULL REFERENCES workflow_projects(project), item_id TEXT NOT NULL,
            assay_id TEXT NOT NULL REFERENCES assay_definitions(id), name_zh TEXT NOT NULL, name_en TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '', result_type TEXT NOT NULL DEFAULT 'numeric', reporting_basis TEXT NOT NULL DEFAULT '', norm_signature TEXT NOT NULL DEFAULT '', aliases_json TEXT NOT NULL DEFAULT '[]', platform_component_id TEXT NOT NULL DEFAULT '', display_order INTEGER NOT NULL DEFAULT 999,
            PRIMARY KEY(project,item_id)
        );

CREATE TABLE specification_assay_components (
            project TEXT NOT NULL, specification_id TEXT NOT NULL REFERENCES specifications(id),
            table_number INTEGER NOT NULL, row_number INTEGER NOT NULL, item_id TEXT NOT NULL,
            PRIMARY KEY(project,specification_id,table_number,row_number),
            FOREIGN KEY(project,item_id) REFERENCES assay_components(project,item_id)
        );

CREATE INDEX idx_assay_components_sig ON assay_components(project, norm_signature);

CREATE TABLE sample_release_results (
            sample_id TEXT NOT NULL REFERENCES sample_entities(id),
            project TEXT NOT NULL REFERENCES workflow_projects(project),
            item_id TEXT NOT NULL,
            specification_id TEXT REFERENCES specifications(id),
            coa_version INTEGER NOT NULL DEFAULT 1,
            raw_value TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT '',
            reporting_basis TEXT NOT NULL DEFAULT '',
            source_id TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(sample_id, item_id, reporting_basis)
        );

CREATE TABLE slot_identity_bridges (
            legacy_slot_id TEXT PRIMARY KEY,
            canonical_slot_id TEXT NOT NULL,
            project TEXT NOT NULL REFERENCES workflow_projects(project),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE INDEX idx_slot_bridges_canonical ON slot_identity_bridges(project, canonical_slot_id);

CREATE TABLE workflow_invalidated_versions (
            version_id TEXT PRIMARY KEY REFERENCES workflow_versions(id),
            project TEXT NOT NULL REFERENCES workflow_projects(project),
            slot_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            invalidated_by TEXT NOT NULL,
            invalidated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE INDEX idx_invalidated_versions_slot ON workflow_invalidated_versions(project, slot_id);

CREATE TABLE project_aliases (
            alias TEXT PRIMARY KEY,
            canonical_project TEXT NOT NULL REFERENCES workflow_projects(project),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE INDEX idx_project_aliases_canonical ON project_aliases(canonical_project);

CREATE TABLE current_specifications (
            project TEXT NOT NULL REFERENCES workflow_projects(project),
            material_scope TEXT NOT NULL CHECK(material_scope IN ('DS','DP','placebo','reference')),
            specification_id TEXT NOT NULL REFERENCES specifications(id),
            PRIMARY KEY(project, material_scope)
        );

CREATE TABLE platform_categories (
            code TEXT PRIMARY KEY,
            display_order INTEGER NOT NULL,
            name_zh TEXT NOT NULL,
            name_en TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT ''
        );

CREATE TABLE platform_subcategories (
            code TEXT PRIMARY KEY,
            category_code TEXT NOT NULL REFERENCES platform_categories(code),
            display_order INTEGER NOT NULL,
            name_zh TEXT NOT NULL,
            name_en TEXT NOT NULL
        );

CREATE TABLE platform_assays (
            id TEXT PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            category_code TEXT NOT NULL REFERENCES platform_categories(code),
            subcategory_code TEXT NOT NULL DEFAULT '',
            display_order INTEGER NOT NULL DEFAULT 999,
            name_zh TEXT NOT NULL,
            name_en TEXT NOT NULL DEFAULT '',
            default_unit TEXT NOT NULL DEFAULT '',
            pharmacopoeia_scope TEXT NOT NULL DEFAULT '',
            modality_tags_json TEXT NOT NULL DEFAULT '[]',
            is_builtin INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE platform_methods (
            id TEXT PRIMARY KEY,
            assay_id TEXT NOT NULL REFERENCES platform_assays(id),
            code TEXT NOT NULL,
            name_zh TEXT NOT NULL,
            name_en TEXT NOT NULL DEFAULT '',
            method_family TEXT NOT NULL DEFAULT '',
            default_unit TEXT NOT NULL DEFAULT '',
            is_builtin INTEGER NOT NULL DEFAULT 0
        );

CREATE TABLE platform_components (
            id TEXT PRIMARY KEY,
            assay_id TEXT NOT NULL REFERENCES platform_assays(id),
            method_id TEXT NOT NULL DEFAULT '',
            code TEXT NOT NULL,
            name_zh TEXT NOT NULL,
            name_en TEXT NOT NULL DEFAULT '',
            pharmacopoeia TEXT NOT NULL DEFAULT '',
            default_unit TEXT NOT NULL DEFAULT '',
            value_kind TEXT NOT NULL DEFAULT 'numeric',
            display_order INTEGER NOT NULL DEFAULT 99,
            is_builtin INTEGER NOT NULL DEFAULT 0
        );

CREATE TABLE platform_aliases (
            id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL CHECK(entity_type IN ('category','assay','method','component','unit')),
            entity_id TEXT NOT NULL,
            raw_alias TEXT NOT NULL,
            norm_signature TEXT NOT NULL,
            locale TEXT NOT NULL DEFAULT 'zh',
            priority INTEGER NOT NULL DEFAULT 10,
            source TEXT NOT NULL DEFAULT 'seed'
        );

CREATE INDEX idx_platform_aliases_lookup ON platform_aliases(entity_type, norm_signature);

CREATE INDEX idx_platform_assays_cat ON platform_assays(category_code, display_order);
