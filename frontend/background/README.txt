Greater Hong Kong background imagery

hong-kong.jpg is a locally hosted background covering longitude 113.72–114.56° E
and latitude 22.05–22.67° N. The accompanying JSON records its exact bounds,
dimensions, source, preparation time, and SHA-256. It is a flat geographic image,
not an elevation model or a replacement for the project's 3D tiles.

The image was assembled from 88 zoom-12 tiles from the official
Lands Department Imagery Map API:
https://portal.csdi.gov.hk/csdi-webpage/apidoc/ImageryMapAPI

It was reprojected from Web Mercator to a north-up EPSG:4326 image. Source sampling
is approximately 35 metres per pixel around Hong Kong. It provides broad regional
context; use the 3D layer for the detailed city view. The service uses imagery
from several dates; the preparation timestamp is not an image capture date.

Copyright belongs to the HKSAR Government and relevant source organisations.
The CSDI terms (https://portal.csdi.gov.hk/csdi-webpage/doc/TNC) permit downloading,
reproducing, and distributing data for commercial and noncommercial purposes,
subject to those terms and attribution to the Government, relevant organisations,
and CSDI Portal. The API additionally requires the Lands Department logo and
copyright notice on the map. The dashboard displays the locally copied official
landsdlogo.jpg, sourced from the official API example:
https://api.hkmapservice.gov.hk/mapapi/sandbox/demos/osm84olimagery-en.html

The official copyright and disclaimer notices
(https://api.portal.hkmapservice.gov.hk/disclaimer) are:

- Map from Lands Department.
- Aerial Photograph from Lands Department.
- Guangdong-Hong Kong-Macao Greater Bay Area Satellite Image 2024 (Satellite Images from Landsat).
- Pan-Pearl River Delta Satellite Image 2016 (Satellite Images from Landsat).
- Globe Satellite Image 2001 (Satellite Images from MODIS).

Satellite imagery is credited to NASA/USGS. See:
NASA data use guidance:
https://www.earthdata.nasa.gov/engage/open-data-services-software-policies/data-use-guidance#toc-licensing-and-copyright
USGS credit guidance:
https://www.usgs.gov/information-policies-and-instructions/acknowledging-or-crediting-usgs

No source endorsement of this dashboard is implied. The original data is supplied
without a warranty of accuracy or fitness for a particular use.

To recreate the local image, run python3 scripts/download_background.py from
the project root. Pillow is needed only for this preparation step; the web server
does not need it. The script downloads at most one image per second, caches source
tiles under .cache/background, validates images, and resumes from valid cached
files. It makes no remote requests when all required source files are cached.
Delete the relevant cache directory only when deliberately refreshing source imagery.
