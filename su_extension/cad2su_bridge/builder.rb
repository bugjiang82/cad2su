# frozen_string_literal: true

require 'json'

module CAD2SU
  module Builder
    ATTR_DICT = 'CAD2SU'

    def self.find_existing_group(model, element_id)
      model.active_entities.grep(Sketchup::Group).find do |grp|
        grp.valid? && grp.get_attribute(ATTR_DICT, 'element_id') == element_id
      end
    end

    def self.clear_all_cad2su(model)
      removed = 0
      model.start_operation('CAD2SU 清空构件', true)
      begin
        targets = model.active_entities.grep(Sketchup::Group).select do |grp|
          grp.valid? && !grp.get_attribute(ATTR_DICT, 'element_id').nil?
        end
        targets.each do |grp|
          grp.erase!
          removed += 1
        end
        model.commit_operation
      rescue StandardError => e
        model.abort_operation
        raise e
      end
      { 'removed_count' => removed }
    end

    def self.apply_manifest(model, payload)
      manifest = payload['manifest'] || {}
      stage = (payload['stage'] || 'all').to_s
      elements = manifest['elements'] || []

      created = []
      updated = []
      skipped = []
      errors = []

      model.start_operation("CAD2SU 建模 (#{stage})", true)
      begin
        elements.each do |el|
          eid = el['element_id'].to_s
          cat = el['category'].to_s
          status = (el['status'] || 'ready').to_s

          if status != 'ready'
            skipped << { 'element_id' => eid, 'reason' => "status=#{status}" }
            next
          end

          if stage != 'all' && cat != stage
            skipped << { 'element_id' => eid, 'reason' => "filtered_by_stage=#{stage}" }
            next
          end

          begin
            existing = find_existing_group(model, eid)
            is_update = !existing.nil?
            existing.erase! if is_update

            grp = build_element_group(model, el)
            if is_update
              updated << { 'element_id' => eid, 'persistent_id' => safe_pid(grp) }
            else
              created << { 'element_id' => eid, 'persistent_id' => safe_pid(grp) }
            end
          rescue StandardError => e
            errors << { 'element_id' => eid, 'error' => "#{e.class}: #{e.message}" }
          end
        end

        model.commit_operation
      rescue StandardError => e
        model.abort_operation
        raise e
      end

      {
        'project_id' => manifest['project_id'],
        'stage' => stage,
        'created_count' => created.length,
        'updated_count' => updated.length,
        'skipped_count' => skipped.length,
        'error_count' => errors.length,
        'created' => created,
        'updated' => updated,
        'skipped' => skipped,
        'errors' => errors
      }
    end

    def self.build_element_group(model, el)
      eid = el['element_id'].to_s
      cat = el['category'].to_s
      level = el['level'].to_s
      pos = el['position'] || {}
      params = el['parameters'] || {}
      rot_deg = (el['rotation_deg'] || 0.0).to_f

      grp = model.active_entities.add_group
      grp.name = "#{eid} [#{cat}]"

      frame_detail = params['frame_detail']
      if frame_detail.is_a?(Hash)
        dx, dy, dz = resolve_box_dims_mm(cat, params)
        build_curtain_window_assembly(model, grp.entities, dx, dy, dz, params, frame_detail)
      elsif params['polygon_mm'].is_a?(Array) && params['polygon_mm'].length >= 3
        build_polygon_prism(grp.entities, params['polygon_mm'], params['height_mm'] || params['thickness_mm'] || 100.0)
        apply_group_material(model, grp, params)
      else
        dx, dy, dz = resolve_box_dims_mm(cat, params)
        build_box(grp.entities, dx, dy, dz)
        apply_group_material(model, grp, params)
      end

      # Apply rotation around local origin (Z axis) then translate to world position (mm -> su)
      if rot_deg.abs > 1e-6
        tr_rot = Geom::Transformation.rotation(Geom::Point3d.new(0, 0, 0), Geom::Vector3d.new(0, 0, 1), rot_deg.degrees)
        grp.transform!(tr_rot)
      end

      tx = Units.mm_to_su(pos['x_mm'] || 0.0)
      ty = Units.mm_to_su(pos['y_mm'] || 0.0)
      tz = Units.mm_to_su(pos['z_mm'] || 0.0)
      grp.transform!(Geom::Transformation.translation(Geom::Vector3d.new(tx, ty, tz)))

      # Tag assignment (cross-version via Compat)
      tag_name = el['tag'].to_s.strip
      tag_name = "CAD2SU_#{cat}" if tag_name.empty?
      layer = Compat.ensure_tag(model, tag_name)
      Compat.assign_tag(grp, layer)

      # Persist full traceability attributes on the group
      grp.set_attribute(ATTR_DICT, 'element_id', eid)
      grp.set_attribute(ATTR_DICT, 'category', cat)
      grp.set_attribute(ATTR_DICT, 'level', level)
      grp.set_attribute(ATTR_DICT, 'parameters_json', JSON.generate(params))
      grp.set_attribute(ATTR_DICT, 'source_refs_json', JSON.generate(el['source_refs'] || []))
      grp
    end

    def self.apply_group_material(model, grp, params)
      color_hex = params['color_hex']
      return if color_hex.nil? || color_hex.to_s.strip.empty?

      opacity = params.key?('opacity') ? params['opacity'].to_f : 1.0
      mat_name = params['material_name']
      mat = Materials.get_or_create(model, color_hex, opacity, mat_name)
      return if mat.nil?

      grp.material = mat
      Materials.paint_faces(grp.entities, mat)
    end

    # Build a multi-material architectural window / curtain wall assembly inside a single Group
    # while keeping exact outer bounding box = [0..dx] x [0..dy] x [0..dz] for zero-error readback.
    def self.build_curtain_window_assembly(model, entities, dx_mm, dy_mm, dz_mm, params, detail)
      # Determine span axis (longer horizontal axis is span, shorter is depth/thickness)
      along_x = dx_mm >= dy_mm
      span_mm = along_x ? dx_mm : dy_mm
      depth_mm = along_x ? dy_mm : dx_mm

      frame_w = (detail['frame_width_mm'] || 70.0).to_f
      mullion_w = (detail['mullion_width_mm'] || 55.0).to_f
      glass_t = [depth_mm * 0.28, 24.0].min
      glass_off = (depth_mm - glass_t) / 2.0

      frame_mat = Materials.get_or_create(
        model,
        detail['frame_color_hex'] || '#2E343B',
        1.0,
        'CAD2SU_Aluminum_Frame'
      )
      glass_mat = Materials.get_or_create(
        model,
        params['color_hex'] || '#7FB6D4',
        params.key?('opacity') ? params['opacity'].to_f : 0.38,
        params['material_name'] || 'CAD2SU_Vision_Glass'
      )
      spandrel_mat = Materials.get_or_create(
        model,
        detail['spandrel_color_hex'] || '#22313F',
        0.96,
        'CAD2SU_Spandrel_Glass'
      )

      # Helper to add a painted sub-box in span/depth/z coordinates
      add_sub = lambda do |s0, d0, z0, ds, dd, dz, mat|
        return if ds <= 1.0 || dd <= 1.0 || dz <= 1.0

        sub = entities.add_group
        if along_x
          build_box_at(sub.entities, s0, d0, z0, ds, dd, dz)
        else
          build_box_at(sub.entities, d0, s0, z0, dd, ds, dz)
        end
        sub.material = mat if mat
        Materials.paint_faces(sub.entities, mat) if mat
      end

      # 1. Outer perimeter aluminum frame (guarantees exact outer bbox = dx x dy x dz!)
      add_sub.call(0.0, 0.0, 0.0, span_mm, depth_mm, frame_w, frame_mat) # bottom sill frame
      add_sub.call(0.0, 0.0, dz_mm - frame_w, span_mm, depth_mm, frame_w, frame_mat) # top head frame
      add_sub.call(0.0, 0.0, frame_w, frame_w, depth_mm, dz_mm - 2.0 * frame_w, frame_mat) # left jamb
      add_sub.call(span_mm - frame_w, 0.0, frame_w, frame_w, depth_mm, dz_mm - 2.0 * frame_w, frame_mat) # right jamb

      # 2. Inner vision glass sheet
      inner_s0 = frame_w
      inner_span = span_mm - 2.0 * frame_w
      inner_z0 = frame_w
      inner_h = dz_mm - 2.0 * frame_w
      add_sub.call(inner_s0, glass_off, inner_z0, inner_span, glass_t, inner_h, glass_mat)

      # 3. Back-painted spandrel glass bands ('0背漆玻璃') at exact slab zones
      spandrels = detail['spandrel_bands_mm'] || []
      spandrels.each do |band|
        next unless band.is_a?(Array) && band.length >= 2

        zb = [band[0].to_f, inner_z0].max
        zt = [band[1].to_f, dz_mm - frame_w].min
        next if zt - zb <= 20.0

        # Slightly thicker than clear glass so spandrel renders cleanly without z-fighting
        sp_t = [glass_t + 16.0, depth_mm - 10.0].min
        sp_off = (depth_mm - sp_t) / 2.0
        add_sub.call(inner_s0, sp_off, zb, inner_span, sp_t, zt - zb, spandrel_mat)
      end

      # 4. Vertical mullions (explicit positions or uniform pitch)
      v_list = (detail['v_mullions_mm'] || []).map(&:to_f)
      if v_list.empty? && detail['v_pitch_mm'].to_f > 200.0
        pitch = detail['v_pitch_mm'].to_f
        pos_s = pitch
        while pos_s < span_mm - frame_w - 150.0
          v_list << pos_s
          pos_s += pitch
        end
      end
      v_list.each do |vx|
        next if vx <= frame_w + 50.0 || vx >= span_mm - frame_w - 50.0

        add_sub.call(vx - mullion_w / 2.0, 0.0, frame_w, mullion_w, depth_mm, dz_mm - 2.0 * frame_w, frame_mat)
      end

      # 5. Horizontal transoms
      h_list = (detail['h_transoms_mm'] || []).map(&:to_f)
      h_list.each do |hz|
        next if hz <= frame_w + 50.0 || hz >= dz_mm - frame_w - 50.0

        add_sub.call(frame_w, 0.0, hz - mullion_w / 2.0, span_mm - 2.0 * frame_w, depth_mm, mullion_w, frame_mat)
      end
    end

    def self.resolve_box_dims_mm(cat, params)
      case cat
      when 'wall'
        [
          (params['length_mm'] || 1000.0).to_f,
          (params['thickness_mm'] || 200.0).to_f,
          (params['height_mm'] || 3000.0).to_f
        ]
      when 'slab', 'roof'
        [
          (params['width_mm'] || 1000.0).to_f,
          (params['depth_mm'] || 1000.0).to_f,
          (params['thickness_mm'] || 150.0).to_f
        ]
      else
        [
          (params['width_mm'] || params['length_mm'] || 500.0).to_f,
          (params['depth_mm'] || params['thickness_mm'] || 500.0).to_f,
          (params['height_mm'] || params['thickness_mm'] || 500.0).to_f
        ]
      end
    end

    def self.build_box(entities, dx_mm, dy_mm, dz_mm)
      build_box_at(entities, 0.0, 0.0, 0.0, dx_mm, dy_mm, dz_mm)
    end

    def self.build_box_at(entities, x0_mm, y0_mm, z0_mm, dx_mm, dy_mm, dz_mm)
      raise ArgumentError, "Non-positive box dimensions: #{dx_mm}, #{dy_mm}, #{dz_mm}" if dx_mm <= 0 || dy_mm <= 0 || dz_mm <= 0

      pts = [
        Units.point_mm(x0_mm, y0_mm, z0_mm),
        Units.point_mm(x0_mm + dx_mm, y0_mm, z0_mm),
        Units.point_mm(x0_mm + dx_mm, y0_mm + dy_mm, z0_mm),
        Units.point_mm(x0_mm, y0_mm + dy_mm, z0_mm)
      ]
      face = entities.add_face(pts)
      raise 'Failed to create base face for box' if face.nil?

      face.reverse! if face.normal.z < 0
      face.pushpull(Units.mm_to_su(dz_mm))
    end

    def self.build_polygon_prism(entities, poly_mm, height_mm)
      raise ArgumentError, "Non-positive extrusion height: #{height_mm}" if height_mm.to_f <= 0

      pts = poly_mm.map { |p| Units.point_mm(p[0], p[1], 0.0) }
      face = entities.add_face(pts)
      raise 'Failed to create base face for polygon prism' if face.nil?

      face.reverse! if face.normal.z < 0
      face.pushpull(Units.mm_to_su(height_mm.to_f))
    end

    def self.safe_pid(entity)
      entity.respond_to?(:persistent_id) ? entity.persistent_id : nil
    end
  end
end
