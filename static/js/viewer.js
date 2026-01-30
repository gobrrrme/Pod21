/**
 * POD21 3D Model Viewer
 * Three.js based viewer for STL and 3MF files
 */

class ModelViewer {
    constructor(containerId, options = {}) {
        this.container = document.getElementById(containerId);
        if (!this.container) {
            console.error('Viewer container not found:', containerId);
            return;
        }

        // Configuration
        this.options = {
            backgroundColor: 0x0a0a0a,
            modelColor: 0xffffff,
            gridColor: 0x2a2a2a,
            gridCenterColor: 0x3a3a3a,
            wireframe: false,
            showGrid: true,
            showAxes: false,
            autoRotate: false,
            ...options
        };

        this.model = null;
        this.modelGroup = new THREE.Group();
        this.originalDimensions = null;

        this.init();
        this.animate();
    }

    init() {
        // Scene
        this.scene = new THREE.Scene();
        this.scene.background = new THREE.Color(this.options.backgroundColor);

        // Camera
        const aspect = this.container.clientWidth / this.container.clientHeight;
        this.camera = new THREE.PerspectiveCamera(45, aspect, 0.1, 1000);
        this.camera.position.set(50, 50, 50);

        // Renderer
        this.renderer = new THREE.WebGLRenderer({
            antialias: true,
            alpha: true
        });
        this.renderer.setSize(this.container.clientWidth, this.container.clientHeight);
        this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
        this.renderer.shadowMap.enabled = true;
        this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        this.container.appendChild(this.renderer.domElement);

        // Controls
        this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
        this.controls.enableDamping = true;
        this.controls.dampingFactor = 0.05;
        this.controls.minDistance = 10;
        this.controls.maxDistance = 500;
        this.controls.autoRotate = this.options.autoRotate;
        this.controls.autoRotateSpeed = 1;

        // Lighting
        this.setupLighting();

        // Grid
        if (this.options.showGrid) {
            this.createGrid();
        }

        // Add model group to scene
        this.scene.add(this.modelGroup);

        // Event listeners
        window.addEventListener('resize', () => this.onWindowResize());

        // Drag and drop
        this.setupDragDrop();
    }

    setupLighting() {
        // Ambient light
        const ambientLight = new THREE.AmbientLight(0xffffff, 0.5);
        this.scene.add(ambientLight);

        // Main directional light
        const mainLight = new THREE.DirectionalLight(0xffffff, 0.8);
        mainLight.position.set(50, 100, 50);
        mainLight.castShadow = true;
        mainLight.shadow.mapSize.width = 2048;
        mainLight.shadow.mapSize.height = 2048;
        mainLight.shadow.camera.near = 0.5;
        mainLight.shadow.camera.far = 500;
        this.scene.add(mainLight);

        // Fill light
        const fillLight = new THREE.DirectionalLight(0xffffff, 0.3);
        fillLight.position.set(-50, 50, -50);
        this.scene.add(fillLight);

        // Rim light
        const rimLight = new THREE.DirectionalLight(0xffffff, 0.2);
        rimLight.position.set(0, -50, 50);
        this.scene.add(rimLight);
    }

    createGrid() {
        // Build plate style grid (like 3D printer bed)
        const gridHelper = new THREE.GridHelper(
            200, 20,
            this.options.gridCenterColor,
            this.options.gridColor
        );
        this.scene.add(gridHelper);

        // Ground plane for shadows
        const groundGeometry = new THREE.PlaneGeometry(200, 200);
        const groundMaterial = new THREE.ShadowMaterial({
            opacity: 0.3
        });
        const ground = new THREE.Mesh(groundGeometry, groundMaterial);
        ground.rotation.x = -Math.PI / 2;
        ground.position.y = -0.1;
        ground.receiveShadow = true;
        this.scene.add(ground);
    }

    setupDragDrop() {
        const dropZone = this.container;

        dropZone.addEventListener('dragover', (e) => {
            e.preventDefault();
            dropZone.classList.add('drag-over');
        });

        dropZone.addEventListener('dragleave', () => {
            dropZone.classList.remove('drag-over');
        });

        dropZone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropZone.classList.remove('drag-over');

            const files = e.dataTransfer.files;
            if (files.length > 0) {
                this.loadFile(files[0]);
            }
        });
    }

    async loadFile(file) {
        const extension = file.name.split('.').pop().toLowerCase();

        // Show loading state
        this.showLoading(true);

        try {
            if (extension === 'stl') {
                await this.loadSTL(file);
            } else if (extension === '3mf') {
                await this.load3MF(file);
            } else {
                throw new Error('Unsupported file format: ' + extension);
            }

            // Dispatch loaded event
            const event = new CustomEvent('modelLoaded', {
                detail: {
                    filename: file.name,
                    stats: this.getModelStats()
                }
            });
            window.dispatchEvent(event);

        } catch (error) {
            console.error('Error loading model:', error);
            this.showError('Failed to load model: ' + error.message);
        } finally {
            this.showLoading(false);
        }
    }

    async loadSTL(file) {
        return new Promise((resolve, reject) => {
            const loader = new THREE.STLLoader();
            const reader = new FileReader();

            reader.onload = (e) => {
                try {
                    const geometry = loader.parse(e.target.result);
                    this.displayModel(geometry);
                    resolve();
                } catch (error) {
                    reject(error);
                }
            };

            reader.onerror = () => reject(new Error('Failed to read file'));
            reader.readAsArrayBuffer(file);
        });
    }

    async load3MF(file) {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();

            reader.onload = async (e) => {
                try {
                    const loader = new THREE.ThreeMFLoader();
                    const object = await loader.parse(e.target.result);

                    // 3MF can contain multiple meshes
                    this.clearModel();

                    if (object.children && object.children.length > 0) {
                        object.traverse((child) => {
                            if (child.isMesh) {
                                this.applyMaterial(child);
                                child.castShadow = true;
                                child.receiveShadow = true;
                            }
                        });
                        this.modelGroup.add(object);
                        this.model = object;
                    }

                    this.centerAndScaleModel();
                    resolve();
                } catch (error) {
                    reject(error);
                }
            };

            reader.onerror = () => reject(new Error('Failed to read file'));
            reader.readAsArrayBuffer(file);
        });
    }

    async loadFromURL(url) {
        this.showLoading(true);

        try {
            const response = await fetch(url);
            if (!response.ok) throw new Error('Failed to fetch model');

            const arrayBuffer = await response.arrayBuffer();
            const extension = url.split('.').pop().toLowerCase().split('?')[0];

            if (extension === 'stl') {
                const loader = new THREE.STLLoader();
                const geometry = loader.parse(arrayBuffer);
                this.displayModel(geometry);
            } else if (extension === '3mf') {
                const loader = new THREE.ThreeMFLoader();
                const object = await loader.parse(arrayBuffer);
                this.clearModel();
                object.traverse((child) => {
                    if (child.isMesh) {
                        this.applyMaterial(child);
                        child.castShadow = true;
                        child.receiveShadow = true;
                    }
                });
                this.modelGroup.add(object);
                this.model = object;
                this.centerAndScaleModel();
            }

            // Dispatch loaded event
            const event = new CustomEvent('modelLoaded', {
                detail: {
                    url: url,
                    stats: this.getModelStats()
                }
            });
            window.dispatchEvent(event);

        } catch (error) {
            console.error('Error loading model from URL:', error);
            this.showError('Failed to load model: ' + error.message);
        } finally {
            this.showLoading(false);
        }
    }

    displayModel(geometry) {
        this.clearModel();

        // Compute vertex normals for smooth shading
        geometry.computeVertexNormals();

        // Create mesh with material
        const mesh = new THREE.Mesh(geometry, this.createMaterial());
        mesh.castShadow = true;
        mesh.receiveShadow = true;

        this.model = mesh;
        this.modelGroup.add(mesh);

        this.centerAndScaleModel();
    }

    createMaterial() {
        return new THREE.MeshPhongMaterial({
            color: this.options.modelColor,
            specular: 0x222222,
            shininess: 25,
            flatShading: false,
            wireframe: this.options.wireframe
        });
    }

    applyMaterial(mesh) {
        mesh.material = this.createMaterial();
    }

    clearModel() {
        while (this.modelGroup.children.length > 0) {
            const child = this.modelGroup.children[0];
            if (child.geometry) child.geometry.dispose();
            if (child.material) {
                if (Array.isArray(child.material)) {
                    child.material.forEach(m => m.dispose());
                } else {
                    child.material.dispose();
                }
            }
            this.modelGroup.remove(child);
        }
        this.model = null;
    }

    centerAndScaleModel() {
        if (!this.model) return;

        // Get bounding box
        const box = new THREE.Box3().setFromObject(this.modelGroup);
        const center = box.getCenter(new THREE.Vector3());
        const size = box.getSize(new THREE.Vector3());

        // Store original dimensions
        this.originalDimensions = {
            x: size.x,
            y: size.y,
            z: size.z
        };

        // Center the model on X and Z, but keep bottom on ground
        this.modelGroup.position.x = -center.x;
        this.modelGroup.position.z = -center.z;
        this.modelGroup.position.y = -box.min.y;

        // Calculate scale to fit in view
        const maxDim = Math.max(size.x, size.y, size.z);
        const targetSize = 50;
        const scale = targetSize / maxDim;

        this.modelGroup.scale.set(scale, scale, scale);

        // Update camera position
        this.camera.position.set(targetSize * 1.5, targetSize * 1.5, targetSize * 1.5);
        this.controls.target.set(0, (size.y * scale) / 2, 0);
        this.controls.update();
    }

    getModelStats() {
        if (!this.model || !this.originalDimensions) {
            return null;
        }

        let triangleCount = 0;
        let vertexCount = 0;

        this.modelGroup.traverse((child) => {
            if (child.isMesh && child.geometry) {
                const geo = child.geometry;
                if (geo.index) {
                    triangleCount += geo.index.count / 3;
                } else if (geo.attributes.position) {
                    triangleCount += geo.attributes.position.count / 3;
                }
                if (geo.attributes.position) {
                    vertexCount += geo.attributes.position.count;
                }
            }
        });

        return {
            dimensions: this.originalDimensions,
            triangles: Math.round(triangleCount),
            vertices: vertexCount,
            volume: this.calculateVolume()
        };
    }

    calculateVolume() {
        // Approximate volume calculation
        let volume = 0;

        this.modelGroup.traverse((child) => {
            if (child.isMesh && child.geometry) {
                const geo = child.geometry;
                const pos = geo.attributes.position;

                if (pos) {
                    for (let i = 0; i < pos.count; i += 3) {
                        const v1 = new THREE.Vector3(pos.getX(i), pos.getY(i), pos.getZ(i));
                        const v2 = new THREE.Vector3(pos.getX(i+1), pos.getY(i+1), pos.getZ(i+1));
                        const v3 = new THREE.Vector3(pos.getX(i+2), pos.getY(i+2), pos.getZ(i+2));

                        // Signed volume of tetrahedron
                        volume += v1.dot(v2.cross(v3)) / 6;
                    }
                }
            }
        });

        return Math.abs(volume);
    }

    showLoading(show) {
        let loader = this.container.querySelector('.viewer-loader');

        if (show) {
            if (!loader) {
                loader = document.createElement('div');
                loader.className = 'viewer-loader';
                loader.innerHTML = `
                    <div class="loader-spinner"></div>
                    <div class="loader-text">Loading model...</div>
                `;
                this.container.appendChild(loader);
            }
            loader.style.display = 'flex';
        } else if (loader) {
            loader.style.display = 'none';
        }
    }

    showError(message) {
        let errorEl = this.container.querySelector('.viewer-error');

        if (!errorEl) {
            errorEl = document.createElement('div');
            errorEl.className = 'viewer-error';
            this.container.appendChild(errorEl);
        }

        errorEl.textContent = message;
        errorEl.style.display = 'block';

        setTimeout(() => {
            errorEl.style.display = 'none';
        }, 5000);
    }

    // View controls
    setWireframe(enabled) {
        this.options.wireframe = enabled;
        this.modelGroup.traverse((child) => {
            if (child.isMesh && child.material) {
                child.material.wireframe = enabled;
            }
        });
    }

    setModelColor(color) {
        this.options.modelColor = color;
        this.modelGroup.traverse((child) => {
            if (child.isMesh && child.material) {
                child.material.color.set(color);
            }
        });
    }

    setAutoRotate(enabled) {
        this.controls.autoRotate = enabled;
    }

    resetView() {
        this.centerAndScaleModel();
    }

    viewFromTop() {
        this.animateCameraTo(0, 100, 0);
    }

    viewFromFront() {
        this.animateCameraTo(0, 50, 100);
    }

    viewFromSide() {
        this.animateCameraTo(100, 50, 0);
    }

    viewIsometric() {
        this.animateCameraTo(75, 75, 75);
    }

    animateCameraTo(x, y, z) {
        const startPos = this.camera.position.clone();
        const endPos = new THREE.Vector3(x, y, z);
        const startTime = Date.now();
        const duration = 500;

        const animate = () => {
            const elapsed = Date.now() - startTime;
            const progress = Math.min(elapsed / duration, 1);
            const eased = 1 - Math.pow(1 - progress, 3);

            this.camera.position.lerpVectors(startPos, endPos, eased);
            this.camera.lookAt(this.controls.target);

            if (progress < 1) {
                requestAnimationFrame(animate);
            }
        };

        animate();
    }

    takeScreenshot() {
        this.renderer.render(this.scene, this.camera);
        return this.renderer.domElement.toDataURL('image/png');
    }

    onWindowResize() {
        const width = this.container.clientWidth;
        const height = this.container.clientHeight;

        this.camera.aspect = width / height;
        this.camera.updateProjectionMatrix();
        this.renderer.setSize(width, height);
    }

    animate() {
        requestAnimationFrame(() => this.animate());
        this.controls.update();
        this.renderer.render(this.scene, this.camera);
    }
}

// STL Loader (inline for convenience)
THREE.STLLoader = class {
    parse(data) {
        const isBinary = (data) => {
            const reader = new DataView(data);
            const faceSize = (32 / 8 * 3) + ((32 / 8 * 3) * 3) + (16 / 8);
            const nFaces = reader.getUint32(80, true);
            const expect = 80 + (32 / 8) + (nFaces * faceSize);
            return expect === reader.byteLength;
        };

        const parseBinary = (data) => {
            const reader = new DataView(data);
            const faces = reader.getUint32(80, true);
            const dataOffset = 84;
            const faceLength = 12 * 4 + 2;

            const geometry = new THREE.BufferGeometry();
            const vertices = [];
            const normals = [];

            for (let face = 0; face < faces; face++) {
                const start = dataOffset + face * faceLength;
                const normalX = reader.getFloat32(start, true);
                const normalY = reader.getFloat32(start + 4, true);
                const normalZ = reader.getFloat32(start + 8, true);

                for (let i = 1; i <= 3; i++) {
                    const vertexStart = start + i * 12;
                    vertices.push(reader.getFloat32(vertexStart, true));
                    vertices.push(reader.getFloat32(vertexStart + 4, true));
                    vertices.push(reader.getFloat32(vertexStart + 8, true));
                    normals.push(normalX, normalY, normalZ);
                }
            }

            geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
            geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));

            return geometry;
        };

        const parseASCII = (data) => {
            const geometry = new THREE.BufferGeometry();
            const vertices = [];
            const normals = [];

            const text = new TextDecoder().decode(data);
            const patternFace = /facet([\s\S]*?)endfacet/g;
            let result;

            while ((result = patternFace.exec(text)) !== null) {
                const text = result[0];

                const patternNormal = /normal[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)/g;
                const normalResult = patternNormal.exec(text);
                const nx = parseFloat(normalResult[1]);
                const ny = parseFloat(normalResult[2]);
                const nz = parseFloat(normalResult[3]);

                const patternVertex = /vertex[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)[\s]+([\-+]?\d+\.?\d*(?:[eE][\-+]?\d+)?)/g;
                let vertexResult;

                while ((vertexResult = patternVertex.exec(text)) !== null) {
                    vertices.push(parseFloat(vertexResult[1]));
                    vertices.push(parseFloat(vertexResult[2]));
                    vertices.push(parseFloat(vertexResult[3]));
                    normals.push(nx, ny, nz);
                }
            }

            geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
            geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));

            return geometry;
        };

        if (isBinary(data)) {
            return parseBinary(data);
        } else {
            return parseASCII(data);
        }
    }
};

// 3MF Loader (basic implementation)
THREE.ThreeMFLoader = class {
    async parse(data) {
        const zip = await this.unzip(data);
        const modelFile = zip['3D/3dmodel.model'] || zip['3d/3dmodel.model'];

        if (!modelFile) {
            throw new Error('No 3D model found in 3MF file');
        }

        const parser = new DOMParser();
        const xml = parser.parseFromString(modelFile, 'application/xml');

        const group = new THREE.Group();
        const meshes = xml.getElementsByTagName('mesh');

        for (const mesh of meshes) {
            const geometry = this.parseMesh(mesh);
            const material = new THREE.MeshPhongMaterial({ color: 0xffffff });
            const threeMesh = new THREE.Mesh(geometry, material);
            group.add(threeMesh);
        }

        return group;
    }

    parseMesh(meshElement) {
        const geometry = new THREE.BufferGeometry();
        const vertices = [];

        const verticesElement = meshElement.getElementsByTagName('vertices')[0];
        const trianglesElement = meshElement.getElementsByTagName('triangles')[0];

        if (!verticesElement || !trianglesElement) {
            return geometry;
        }

        // Parse vertices
        const vertexList = [];
        const vertexElements = verticesElement.getElementsByTagName('vertex');
        for (const v of vertexElements) {
            vertexList.push([
                parseFloat(v.getAttribute('x')),
                parseFloat(v.getAttribute('y')),
                parseFloat(v.getAttribute('z'))
            ]);
        }

        // Parse triangles
        const triangleElements = trianglesElement.getElementsByTagName('triangle');
        for (const t of triangleElements) {
            const v1 = parseInt(t.getAttribute('v1'));
            const v2 = parseInt(t.getAttribute('v2'));
            const v3 = parseInt(t.getAttribute('v3'));

            vertices.push(...vertexList[v1]);
            vertices.push(...vertexList[v2]);
            vertices.push(...vertexList[v3]);
        }

        geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
        geometry.computeVertexNormals();

        return geometry;
    }

    async unzip(data) {
        // Basic ZIP parsing for 3MF files
        const view = new DataView(data);
        const files = {};

        let offset = 0;
        while (offset < data.byteLength - 4) {
            const sig = view.getUint32(offset, true);
            if (sig !== 0x04034b50) break; // Local file header signature

            const compressionMethod = view.getUint16(offset + 8, true);
            const compressedSize = view.getUint32(offset + 18, true);
            const uncompressedSize = view.getUint32(offset + 22, true);
            const fileNameLength = view.getUint16(offset + 26, true);
            const extraFieldLength = view.getUint16(offset + 28, true);

            const fileName = new TextDecoder().decode(
                new Uint8Array(data, offset + 30, fileNameLength)
            );

            const fileDataStart = offset + 30 + fileNameLength + extraFieldLength;
            const fileData = new Uint8Array(data, fileDataStart, compressedSize);

            if (compressionMethod === 0) {
                // Stored (no compression)
                files[fileName] = new TextDecoder().decode(fileData);
            } else if (compressionMethod === 8) {
                // Deflate - properly await async decompression
                try {
                    const decompressed = await this.inflate(fileData);
                    files[fileName] = new TextDecoder().decode(decompressed);
                } catch (e) {
                    console.warn('Failed to decompress:', fileName, e);
                }
            }

            offset = fileDataStart + compressedSize;
        }

        return files;
    }

    async inflate(data) {
        // Async inflate implementation for DEFLATE compression
        try {
            const ds = new DecompressionStream('deflate-raw');
            const writer = ds.writable.getWriter();
            writer.write(data);
            writer.close();

            const arrayBuffer = await new Response(ds.readable).arrayBuffer();
            return new Uint8Array(arrayBuffer);
        } catch (e) {
            console.warn('DecompressionStream failed, returning raw data:', e);
            // Fallback: return as-is
            return data;
        }
    }
};

// Initialize viewer when DOM is ready
let viewer;
document.addEventListener('DOMContentLoaded', () => {
    const container = document.getElementById('viewer-container');
    if (container) {
        viewer = new ModelViewer('viewer-container');
    }
});
