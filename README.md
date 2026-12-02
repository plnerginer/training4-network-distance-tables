# Training 4: Network Distance Tables

ArcGIS Pro tools for the Advanced GIS Training 4 exercise. Create directional postal-zone travel-time tables for the Current (`Original`) and alternative road scenarios and optionally compare the results with FlowMap.

## Get started

1. Download the [student toolbox](Training4_Student_Toolbox.zip) and the [student manual](Training4_Student_Manual.docx).
2. Extract the toolbox ZIP. Keep the `.pyt` and `.pyt.xml` files together. In ArcGIS Pro, right-click **Toolboxes** in the Catalog pane, choose **Add Toolbox**, and select `Training4_DistanceTables_v2.pyt`.
3. Follow the manual to prepare the centres with **Calculate Locations**. Run **Create Network Distance Table** for `Original`, then run all time-based modes with a new table prefix.

You need ArcGIS Pro with Network Analyst and the course's Training 3 network dataset and PC4 postal centres. Obtain the course data through the course distribution channel.

## Documentation and validation

- [Tool documentation](Training4_Tool_Documentation.docx): installation, inputs, settings and outputs.
- [FlowMap and ArcGIS Pro comparison](Training4_FlowMap_ArcGISPro_Comparison.docx): scenario mapping and the measured differences for all five scenarios.
- [Optional validation toolbox](Training4_OD_Validation.zip): compares existing OD tables using the separate FlowMap reference archive.

On the course dataset, all 6,238,445 scenario-by-OD records matched by origin and destination code. Of these, 99.29% differed by no more than 0.01 seconds; the largest absolute difference was 0.517270 seconds.
