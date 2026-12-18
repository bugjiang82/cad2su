# frozen_string_literal: true

require 'json'
require 'time'

module CAD2SU
  module Readback
    ATTR_DICT = 'CAD2SU'

    def self.collect(model)
      items = []
      model.active_entities.grep(Sketchup::Group).each do |grp|
        next unless grp.valid?

        eid = grp.get_attribute(ATTR_DICT, 'element_id')
        next if eid.nil? || eid.to_s.empty?

        bb = grp.bounds
        min_mm = [Units.su_to_mm(bb.min.x), Units.su_to_mm(bb.min.y), Units.su_to_mm(bb.min.z)]
        max_mm = [Units.su_to_mm(bb.max.x), Units.su_to_mm(bb.max.y), Units.su_to_mm(bb.max.z)]
        size_mm = [
          (max_mm[0] - min_mm[0]).round(3),
          (max_mm[1] - min_mm[1]).round(3),
          (max_mm[2] - min_mm[2]).round(3)
        ]

        srefs_raw = grp.get_attribute(ATTR_DICT, 'source_refs_json')
        source_refs = begin
          srefs_raw ? JSON.parse(srefs_raw) : []
        rescue StandardError
          []
        end

        items << {
          'element_id' => eid,
          'persistent_id' => grp.respond_to?(:persistent_id) ? grp.persistent_id : nil,
          'name' => grp.name,
          'category' => grp.get_attribute(ATTR_DICT, 'category'),
          'level' => grp.get_attribute(ATTR_DICT, 'level'),
          'tag' => grp.layer ? grp.layer.name : nil,
          'bbox_min_mm' => min_mm,
          'bbox_max_mm' => max_mm,
          'bbox_size_mm' => size_mm,
          'source_refs' => source_refs
        }
      end

      {
        'readback_at' => Time.now.utc.iso8601,
        'su_version' => Sketchup.version,
        'ruby_version' => RUBY_VERSION,
        'model_path' => model.path,
        'element_count' => items.length,
        'elements' => items
      }
    end
  end
end
