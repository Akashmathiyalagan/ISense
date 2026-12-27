export interface DetectedStandard {
  standardCode: string;
  standardTitle: string;
  category: string;
  scheme: string;
  division: string;
  scopeSummary: string;
  checklist: string[];
}

export const BIS_STANDARDS_CATALOG: DetectedStandard[] = [
  {
    standardCode: 'IS 16221 (Part 2) / IS 16169',
    standardTitle: 'Safety of Power Converters for Photovoltaic Power Systems & Islanding Prevention',
    category: 'Solar & Renewable Equipment',
    scheme: 'Compulsory Registration Scheme (CRS) — MNRE Quality Order',
    division: 'Solar Energy Division (ETD 28)',
    scopeSummary: 'Grid anti-islanding trip time (< 2.0s), DC input isolation (> 1 MΩ at 1000V DC), and full load conversion efficiency (> 95%).',
    checklist: [
      'Anti-Islanding Test Report (IS 16169)',
      'DC Overvoltage & Ground Fault Isolation Report',
      'Manufacturer Factory Registration & QAP',
      'PCB Trace Clearance & Creepage Certificate',
    ],
  },
  {
    standardCode: 'IS 374 : 2019',
    standardTitle: 'Electric Ceiling Type Fans and Regulators — Specification',
    category: 'Household Electrical Appliances',
    scheme: 'DPIIT Quality Control Order (QCO) / Mandatory ISI Scheme',
    division: 'Electrotechnical Division (ETD 32)',
    scopeSummary: 'Minimum air delivery (210 m³/min for 1200mm sweep), BLDC motor service value (5.0 m³/min/W), and 1000N shackle safety pin integrity.',
    checklist: [
      'Air Delivery Wind Tunnel Test Report',
      'Suspension Shackle Tensile Strength Test',
      'Motor Temperature Rise & Insulation Test',
      'BEE Star Rating Registration Dossier',
    ],
  },
  {
    standardCode: 'IS 1293 : 2019 / IS 13252',
    standardTitle: 'Plugs and Socket-Outlets of Rated Voltage up to 250V & Smart IT Safety',
    category: 'Smart Devices & IoT',
    scheme: 'DPIIT QCO & MeitY CRS Mandatory Order',
    division: 'Electrical Accessories (ETD 14)',
    scopeSummary: 'Solid 6A/16A pin dimensional tolerances, 750°C Glow Wire flammability resistance, and 4.0mm creepage distance.',
    checklist: [
      'Pin Dimensional Gauging Report',
      '750°C Glow Wire Heat Test Certificate',
      'Relay High-Voltage Switching Endurance',
      'Factory Calibration Records for High Voltage Rig',
    ],
  },
  {
    standardCode: 'IS 16046 (Part 2) : 2018',
    standardTitle: 'Secondary Lithium Cells and Batteries for Portable Applications',
    category: 'Electronics & IT Products',
    scheme: 'MeitY Compulsory Registration Scheme (CRS)',
    division: 'Batteries & Energy Storage (LITD 10)',
    scopeSummary: 'Continuous charging endurance, external short-circuit protection at 55°C, and 130°C thermal abuse containment without explosion.',
    checklist: [
      'External Short-Circuit Test Report',
      'Thermal Abuse & Drop Test (1.0m)',
      'Cell UN 38.3 Transportation Compliance',
      'Factory Quality Plan for Cell Balancing',
    ],
  },
  {
    standardCode: 'IS 13252 (Part 1) / IS 16333',
    standardTitle: 'Information Technology Equipment Safety & Indian Language Support for Mobile Handsets',
    category: 'Electronics & IT Products',
    scheme: 'MeitY Compulsory Registration Scheme (CRS)',
    division: 'Electronics & IT Division (LITD 06)',
    scopeSummary: 'Specific Absorption Rate (SAR ≤ 1.6 W/kg), 22 official Indian scheduled language font display, and charger electrical safety.',
    checklist: [
      'SAR Lab Test Report from NABL Lab',
      'Indian Language Script Verification Certificate',
      'AC Power Adapter Test Report (IS 13252)',
      'IMEI TAC Certificate from DoT',
    ],
  },
  {
    standardCode: 'IS 13252 (Part 1) : 2010',
    standardTitle: 'Information Technology Equipment — Safety — General Requirements',
    category: 'Electronics & IT Products',
    scheme: 'MeitY Compulsory Registration Scheme (CRS)',
    division: 'Electronics & IT Division (LITD 06)',
    scopeSummary: 'Protective earthing impedance, touch leakage current (< 0.25mA), and power supply casing flammability rating (UL94 V-0).',
    checklist: [
      'Electrical Shock Protection Report',
      'Battery Safety Certificate (IS 16046 Part 2)',
      'SMPS Power Supply Test Report',
      'Factory DIC / Registration Deed',
    ],
  },
  {
    standardCode: 'IS 616 : 2017 / IEC 60065',
    standardTitle: 'Audio, Video and Similar Electronic Apparatus — Safety Requirements',
    category: 'Consumer Electronics',
    scheme: 'MeitY Compulsory Registration Scheme (CRS)',
    division: 'Audio Video Electronics (LITD 07)',
    scopeSummary: 'Dielectric strength test (4000V AC surge), sound pressure acoustic hazard limitation, and display enclosure flame retardance.',
    checklist: [
      'High-Voltage Flash Test Report',
      'Audio Acoustic Pressure Safety Report',
      'Flame Retardancy Test of Back Cover',
      'Factory Production Line High-Pot Test Log',
    ],
  },
  {
    standardCode: 'IS 2082 : 2018 / IS 302',
    standardTitle: 'Stationary Storage Type Electric Water Heaters — Safety & Efficiency',
    category: 'Household Electrical Appliances',
    scheme: 'Mandatory ISI Mark Scheme — Quality Control Order',
    division: 'Household Appliances (ETD 32)',
    scopeSummary: 'Hydrostatic tank pressure burst test (1.0 MPa), non-self-resetting thermal cut-out trip (< 95°C), and standing heat loss (kWh/24h).',
    checklist: [
      'Hydrostatic Pressure Burst Test Report',
      'Thermal Cut-Out & Thermostat Test',
      'Corrosion Resistance Inner Tank Report',
      'Standing Energy Loss Verification',
    ],
  },
  {
    standardCode: 'IS 1391 (Part 1 & 2) : 2017',
    standardTitle: 'Room Air Conditioners — Specification for Split and Unitary Systems',
    category: 'Household Electrical Appliances',
    scheme: 'DPIIT Quality Control Order & BEE Star Rating',
    division: 'Refrigeration & AC Division (MED 03)',
    scopeSummary: 'Calorimeter cooling capacity test, maximum operating pressure containment, and eco-friendly refrigerant leakage detection.',
    checklist: [
      'Calorimeter Room Cooling Capacity Report',
      'High Pressure Gas Line Burst Test',
      'BEE Star Labeling Test Dossier',
      'Refrigerant Leakage Alarm Inspection',
    ],
  },
  {
    standardCode: 'IS 17550 (Part 1) : 2021',
    standardTitle: 'Household Refrigerating Appliances — Characteristics and Test Methods',
    category: 'Household Electrical Appliances',
    scheme: 'DPIIT Quality Control Order',
    division: 'Refrigeration & AC Division (MED 03)',
    scopeSummary: 'Pull-down temperature cycling, storage temperature stability in freezer (-18°C), and magnetic door gasket hermetic sealing.',
    checklist: [
      'Pull-down Temperature Cycling Report',
      'Door Gasket Magnetic Seal Durability',
      'Flammable Refrigerant Isobutane (R600a) Safety',
      'Energy Consumption Pull-Down Test',
    ],
  },
  {
    standardCode: 'IS 4151 : 2020',
    standardTitle: 'Protective Helmets for Two-Wheeler Riders — Specification',
    category: 'Automotive & Road Safety',
    scheme: 'MoRTH Mandatory ISI Certification Scheme',
    division: 'Transport Engineering (TED 18)',
    scopeSummary: 'Impact attenuation against hemispherical and flat anvils, chinstrap retention dynamic extension, and visor optical clarity.',
    checklist: [
      'Impact Attenuation Test Report (NABL Lab)',
      'Chinstrap Dynamic Extension & Slippage Report',
      'Visor Scratch Resistance & Light Transmittance',
      'Factory Batch Helmet Testing Protocol',
    ],
  },
  {
    standardCode: 'IS 9873 (Part 1) : 2019',
    standardTitle: 'Safety of Toys — Mechanical and Physical Properties & Electric Safety',
    category: 'Consumer Goods & Toys',
    scheme: 'DPIIT Toys (Quality Control) Order',
    division: 'Consumer Products (CPD 24)',
    scopeSummary: 'Small parts choking hazard cylinder gauge, sharp edge assessment, and migration of toxic heavy metals (lead, cadmium, mercury).',
    checklist: [
      'Small Parts Choking Risk Lab Certificate',
      'Heavy Metals Toxicological Migration Report',
      'Electric Toy Battery Compartment Interlock',
      'BIS Scheme of Inspection and Testing (SIT)',
    ],
  },
  {
    standardCode: 'IS 16102 (Part 1) : 2012',
    standardTitle: 'Self-Ballasted LED-Lamps for General Lighting Services — Safety Requirements',
    category: 'Lighting & Electrotechnical',
    scheme: 'Compulsory Registration Scheme (CRS)',
    division: 'Electrotechnical Division (ETD 23)',
    scopeSummary: 'Photobiological safety (RG0/RG1 blue light hazard), cap retention torque test (3.0 Nm), and 4000V AC dielectric breakdown.',
    checklist: [
      'NABL Accredited Safety Test Report (IS 16102 Part 1)',
      'Photobiological Blue Light Safety Certificate',
      'Cap Torque Retention Test Certificate',
      'Quality Assurance Plan (QAP) for SMD Assembly',
    ],
  },
];

export const detectProductStandard = (productName: string, category: string = ''): DetectedStandard => {
  const nameLower = (productName || '').toLowerCase().trim();

  // Never let a default/stale category force an unrelated standard when productName is empty or unrecognized.
  if (nameLower.includes('solar') || nameLower.includes('photovoltaic') || nameLower.includes('grid tie')) {
    return BIS_STANDARDS_CATALOG[0];
  }
  if (nameLower.includes('fan') || nameLower.includes('bldc')) {
    return BIS_STANDARDS_CATALOG[1];
  }
  if (nameLower.includes('plug') || nameLower.includes('socket') || nameLower.includes('smart plug') || nameLower.includes('smart switch')) {
    return BIS_STANDARDS_CATALOG[2];
  }
  if (nameLower.includes('battery') || nameLower.includes('power bank') || nameLower.includes('lithium')) {
    return BIS_STANDARDS_CATALOG[3];
  }
  if (nameLower.includes('mobile') || nameLower.includes('smartphone') || nameLower.includes('phone') || nameLower.includes('handset')) {
    return BIS_STANDARDS_CATALOG[4];
  }
  if (nameLower.includes('laptop') || nameLower.includes('notebook') || nameLower.includes('tablet') || nameLower.includes('computer')) {
    return BIS_STANDARDS_CATALOG[5];
  }
  if (nameLower.includes('adapter') || nameLower.includes('charger') || nameLower.includes('fast charger') || nameLower.includes('smps') || nameLower.includes('power supply')) {
    return BIS_STANDARDS_CATALOG[5];
  }
  if (nameLower.includes('tv') || nameLower.includes('television') || nameLower.includes('display') || nameLower.includes('monitor')) {
    return BIS_STANDARDS_CATALOG[6];
  }
  if (nameLower.includes('water heater') || nameLower.includes('geyser') || nameLower.includes('immersion')) {
    return BIS_STANDARDS_CATALOG[7];
  }
  if (nameLower.includes('air conditioner') || nameLower.includes('ac unit') || nameLower.includes('split ac')) {
    return BIS_STANDARDS_CATALOG[8];
  }
  if (nameLower.includes('refrigerator') || nameLower.includes('fridge') || nameLower.includes('freezer')) {
    return BIS_STANDARDS_CATALOG[9];
  }
  if (nameLower.includes('helmet') || nameLower.includes('headgear')) {
    return BIS_STANDARDS_CATALOG[10];
  }
  if (nameLower.includes('toy') || nameLower.includes('doll')) {
    return BIS_STANDARDS_CATALOG[11];
  }
  if (nameLower.includes('led') || nameLower.includes('bulb') || nameLower.includes('lamp') || nameLower.includes('lighting')) {
    return BIS_STANDARDS_CATALOG[12];
  }

  // Unrecognized, misspelled, or ambiguous products (such as "remote car" / "remort car") must NOT
  // be forced into Solar or IT standards.
  return {
    standardCode: 'Under Determination',
    standardTitle: 'Standard applicability requires product clarification and scope verification',
    category: category || 'Requires classification',
    scheme: 'Requires verification against official BIS Scheme-I / CRS lists',
    division: 'Bureau of Indian Standards — Scope Determination Pending',
    scopeSummary: 'Insufficient product-specific regulatory evidence from the product name alone. Complete Product Assessment or confirm intended use and technical specifications.',
    checklist: [
      'Product Technical Data Sheet',
      'Intended Use & Target User Specification',
      'Manufacturer Incorporation & Factory License',
    ],
  };
};
