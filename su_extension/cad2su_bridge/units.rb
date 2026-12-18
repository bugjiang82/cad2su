# frozen_string_literal: true

module CAD2SU
  module Units
    MM_PER_INCH = 25.4

    # Convert millimeters to SketchUp internal inches (Float).
    def self.mm_to_su(mm)
      mm.to_f / MM_PER_INCH
    end

    # Convert SketchUp internal inches to millimeters (Float rounded to 3 decimals).
    def self.su_to_mm(inches)
      (inches.to_f * MM_PER_INCH).round(3)
    end

    def self.point_mm(x_mm, y_mm, z_mm = 0.0)
      Geom::Point3d.new(mm_to_su(x_mm), mm_to_su(y_mm), mm_to_su(z_mm))
    end
  end
end
